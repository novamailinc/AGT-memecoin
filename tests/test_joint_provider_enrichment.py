import json
from pathlib import Path
from daemon.intelligence.acquisition.helius_streams import normalize_parsed_transaction,verify_with_own_decoder

def fixture():
    return json.loads((Path(__file__).parent/'fixtures/provider_joint/finalized-pump-transaction.json').read_text())

def test_actual_current_parsed_events_envelope():
    data=fixture();event=normalize_parsed_transaction(data['helius'][0])
    assert event['signature']==data['raw']['transaction']['signatures'][0]
    assert event['slot']==data['raw']['slot']
    assert event['status']=='error' # real reverted transaction must not become ok
    assert event['verification_status']=='parsed_unverified'
    assert event['fee']==data['raw']['meta']['fee']
    verdict=verify_with_own_decoder(event,data['raw'])
    assert verdict['verification_status']=='verified'
    assert verdict['status']=='error' # agreement never repairs a reverted execution

def test_item_error_not_normalized_as_decoded():
    assert normalize_parsed_transaction({'signature':'sig','parserStatus':'ERROR','parserError':{'code':'transaction_not_found'}}) is None

def test_unknown_execution_status_stays_unknown():
    x=fixture()['helius'][0];x['parsed']['transactionStatus']='FUTURE_STATUS'
    e=normalize_parsed_transaction(x)
    assert e['status']=='unknown'
    assert not e['execution_status_known']

class Client:
    def __init__(self,event):self.event=event;self.calls=0
    def configured(self):return True
    def parse_transactions(self,sigs,reason):
        assert reason=='decoder_unconfident'
        self.calls+=1
        return {'kind':'ok','result':[self.event],'credits':10}

def test_durable_dedup_and_cap(tmp_path):
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    d=fixture();e=normalize_parsed_transaction(d['helius'][0]);c=Client(e)
    s=SelectiveEnrichment(tmp_path,client=c,max_requests=1)
    sig=e['signature'];a=s.investigate(sig,d['raw'])
    assert not a['decision_usable'] and a['verification']['status']=='error'
    assert s.investigate(sig,d['raw'])==a
    assert SelectiveEnrichment(tmp_path,client=c,max_requests=1).investigate(sig,d['raw'])==a
    assert c.calls==1
    import copy
    raw=copy.deepcopy(d['raw']);raw['transaction']['signatures']=['another']
    assert s.investigate('another',raw)['status']=='hard_cap'
    assert c.calls==1

def test_actual_logstream_consumer_never_promotes_enrichment(tmp_path,monkeypatch):
    from daemon.launch_scanner.logstream import LogStream
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    import copy
    d=fixture();raw=copy.deepcopy(d['raw']);raw['meta']['err']=None
    raw['transaction']['message']['instructions']=[];raw['meta']['innerInstructions']=[]
    raw['meta']['postTokenBalances']=[]
    event=normalize_parsed_transaction(d['helius'][0]);c=Client(event)
    ls=LogStream(intake_home=tmp_path);ls._http_rpc=lambda *args:raw
    ls._selective_enricher=SelectiveEnrichment(tmp_path,client=c)
    assert ls._mint_for_signature(event['signature']) is None
    ls._selective_enricher._jobs.join()
    assert c.calls==1
    assert ls._last_enrichment['status']=='queued'
    assert ls._last_enrichment['decision_usable'] is False

def test_reverted_raw_never_calls_enrichment(tmp_path):
    from daemon.launch_scanner.logstream import LogStream
    ls=LogStream(intake_home=tmp_path);d=fixture();ls._http_rpc=lambda *args:d['raw']
    class Bomb:
        def investigate(self,*a):raise AssertionError('must not enrich failed execution')
    ls._selective_enricher=Bomb()
    assert ls._mint_for_signature(d['helius'][0]['signature']) is None

def test_three_keys_one_account_pacer_is_the_only_gate(tmp_path,monkeypatch):
    # Batch 5 (N2): the selective path's own SQLite cooldown is
    # gone. The ONLY admission control is the shared fleet pacer
    # inside the parsed-events client, so a refusal from the client
    # (standing in here for a pacer refusal: no HTTP was made,
    # nothing billed) must NOT burn a lifetime slot and must NOT
    # block a different signature. Each investigation reaches the
    # client; each refusal releases its claim and may retry.
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    import copy
    import sqlite3
    for i in (1,2,3):monkeypatch.setenv('HELIUS_API_KEY_%d'%i,'fixture-key-%d'%i)
    s=SelectiveEnrichment(tmp_path)
    seen=[]
    for label,client in s.clients:
        def response(*a,label=label):
            seen.append(label);return {'kind':'rate_limited','result':None,'credits':None}
        client.parse_transactions=response
    d=fixture();sig=d['raw']['transaction']['signatures'][0]
    first=s.investigate(sig,d['raw'])
    assert first['kind']=='rate_limited' and len(seen)==1
    assert first['billing_account']=='helius_main'
    assert first['decision_usable'] is False
    raw=copy.deepcopy(d['raw']);raw['transaction']['signatures']=['different']
    second=s.investigate('different',raw)
    assert second['status']!='shared_cooldown'
    assert second['kind']=='rate_limited' and len(seen)==2
    # A refused investigation stored nothing and burned no slot:
    # retrying it reaches the client again instead of hitting an
    # unresolved claim or the hard cap.
    assert s.investigate('different',raw)['kind']=='rate_limited'
    assert len(seen)==3
    assert s.investigate(sig,d['raw'])['kind']=='rate_limited'
    assert len(seen)==4
    # The second admission control is gone from code and from state.
    db=sqlite3.connect(str(tmp_path/'selective_enrichment.sqlite3'))
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert 'admission' not in tables
    assert db.execute('SELECT count(*) FROM investigations').fetchone()[0]==0


def test_real_client_without_account_home_is_refused(tmp_path):
    # Fail closed: a real parsed-events client with no account_home
    # would call Helius with no pacer at all. investigate() must
    # refuse it before any HTTP, never zero pacing.
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    from daemon.intelligence.acquisition.helius_parsed_events import HeliusParsedEventsClient
    def bomb(*a,**k):
        raise AssertionError('no HTTP without a pacer')
    real=HeliusParsedEventsClient(api_key='fixture',_opener=bomb)
    s=SelectiveEnrichment(tmp_path,client=real)
    assert getattr(real,'account_home',None)==str(tmp_path)
    del real.account_home
    d=fixture();sig=d['raw']['transaction']['signatures'][0]
    got=s.investigate(sig,d['raw'])
    assert got['status']=='pacing_unavailable'
    assert got['decision_usable'] is False

def test_unresolved_claim_never_automatically_rebilled(tmp_path):
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    d=fixture();c=Client(normalize_parsed_transaction(d['helius'][0]));s=SelectiveEnrichment(tmp_path,client=c)
    sig=d['raw']['transaction']['signatures'][0]
    with s._db() as db:db.execute('INSERT INTO investigations VALUES (?,?,?,?)',(sig,'claimed',None,1))
    assert s.investigate(sig,d['raw'])['status']=='unresolved_claim'
    assert c.calls==0


def test_sparse_actual_event_cannot_claim_verification():
    d=fixture();e=normalize_parsed_transaction(d['helius'][0])
    for k in ('slot','fee','instructions'):e.pop(k)
    assert verify_with_own_decoder(e,d['raw'])['verification_status']=='unverifiable'

def test_slow_optional_transport_does_not_stall_submit(tmp_path):
    import threading,time
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    entered=threading.Event();release=threading.Event()
    class Slow(Client):
        def parse_transactions(self,*args):
            entered.set();release.wait(2)
            return super().parse_transactions(*args)
    d=fixture();s=SelectiveEnrichment(tmp_path,client=Slow(normalize_parsed_transaction(d['helius'][0])))
    sig=d['raw']['transaction']['signatures'][0]
    try:
        start=time.monotonic();assert s.submit(sig,d['raw'])['status']=='queued'
        assert time.monotonic()-start<.25
        assert entered.wait(1)
        for i in range(8):assert s.submit(sig,d['raw'])['status']=='queued'
        assert s.submit(sig,d['raw'])['status']=='queue_full'
    finally:release.set();s._jobs.join()

def test_actual_stream_wrapper_retains_top_level_instructions():
    from daemon.intelligence.acquisition.helius_streams import parse_notification
    p=Path(__file__).parent/'fixtures/provider_joint/confirmed-pump-stream-event.json'
    msg=json.loads(p.read_text());kind,e=parse_notification(msg)
    assert kind=='notification'
    assert e['signature']==msg['params']['result']['value']['transaction']['signature']
    assert e['instructions']==msg['params']['result']['value']['instructions']
    assert len(e['instructions'])>0
    assert e['verification_status']=='parsed_unverified'


def test_malformed_instruction_program_identity_unverifiable():
    d=fixture();e=normalize_parsed_transaction(d['helius'][0])
    for instructions in ([{}],[None],[{'programId':''}],[{'programId':3}]):
        e['instructions']=instructions
        assert verify_with_own_decoder(e,d['raw'])['verification_status']=='unverifiable'

def test_worker_exits_then_restarts_without_orphaned_jobs(tmp_path):
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    import time
    d=fixture();c=Client(normalize_parsed_transaction(d['helius'][0]));s=SelectiveEnrichment(tmp_path,client=c)
    sig=d['raw']['transaction']['signatures'][0]
    s.submit(sig,d['raw']);s._jobs.join()
    first=s._worker
    first.join(timeout=2)
    assert not first.is_alive()
    assert s.submit(sig,d['raw'])['status']=='queued'
    s._jobs.join()
    assert c.calls==1 # durable dedup survives worker lifetime
    assert s._jobs.qsize()==0

def test_scanner_unresolved_intake_recovers_preclaim_queue_loss(tmp_path):
    from daemon.launch_scanner.logstream import LogStream
    from daemon.intelligence.acquisition.selective_enrichment import SelectiveEnrichment
    import copy
    d=fixture();raw=copy.deepcopy(d['raw']);raw['meta']['err']=None
    raw['transaction']['message']['instructions']=[];raw['meta']['innerInstructions']=[];raw['meta']['postTokenBalances']=[]
    sig=raw['transaction']['signatures'][0]
    first=LogStream(intake_home=tmp_path)
    assert first._intake.receive(sig)
    class LostBeforeClaim:
        def submit(self,*a):return {'status':'queued','decision_usable':False}
    first._selective_enricher=LostBeforeClaim();first._http_rpc=lambda *a:raw
    assert first._mint_for_signature(sig) is None
    # Rebuild objects as after process loss. Only durable intake survives.
    second=LogStream(intake_home=tmp_path)
    client=Client(normalize_parsed_transaction(d['helius'][0]))
    second._selective_enricher=SelectiveEnrichment(tmp_path,client=client)
    second._http_rpc=lambda *a:raw
    second._retry_pending();second._selective_enricher._jobs.join()
    assert client.calls==1
    assert sig in second._intake.pending() # unresolved, never autoaccepted
    assert second.drain()==[] # no fabricated candidate from enrichment
    second._last_retry_ts=0
    second._last_rpc_ts=0
    second._retry_pending();second._selective_enricher._jobs.join()
    assert client.calls==1 # observed diagnostics durable, no repeat billing
