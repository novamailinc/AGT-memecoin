"""`python3 -m daemon.intelligence`: the intelligence runtime daemon.

Supervised by the resident supervisor (scripts/supervisor roster
entry `daemon.intelligence`, Phase 3 item (m) 2026-11-29) and
health-checked every 5 min by the AGT scheduler job
`intelligence-health-check` (deploy/agt/scheduler.py), which exits 0
only when the runtime reports state "ok" with a fresh status.json.
Streams come from INTELLIGENCE_STREAMS (`key=address,...`, parsed by
daemon.intelligence.runtime.parse_streams); with none configured it
runs idle and reports state "unconfigured" (never "ok"). Shadow only;
no trading path.
"""
import logging
import sys

from daemon.common import Daemon, get_home, main

from daemon.intelligence import runtime as _runtime

logger = logging.getLogger("forex_agent.daemon.intelligence")


class IntelligenceDaemon(Daemon):
    name = "intelligence"
    interval = 30.0

    def __init__(self, interval=None, runtime=None):
        Daemon.__init__(self, interval=interval)
        self._runtime = runtime

    def run_once(self):
        if self._runtime is None:
            self._runtime = _runtime.build_runtime(get_home())
        status = self._runtime.run_cycle()
        if status["state"] != _runtime.STATE_OK:
            logger.warning("intelligence runtime state=%s", status["state"])

    def run_forever(self):
        try:
            return Daemon.run_forever(self)
        finally:
            rt = self._runtime
            if rt is not None:
                try:
                    rt.state.save()
                    rt.store.close()
                except Exception:
                    logger.exception("intelligence runtime close failed")


if __name__ == "__main__":
    sys.exit(main(IntelligenceDaemon, sys.argv[1:]))
