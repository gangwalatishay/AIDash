"""Background worker (RQ). Run: python -m app.worker [queues...]

Queues: ingest (file processing), default (alerts, notifications), reports (exports, scheduled
reports). Each can be scaled independently (separate deployments per queue)."""

from __future__ import annotations

import os
import sys

# macOS kills a forked child if the parent process has initialised Objective-C classes (system proxy lookup,
# keychain, ...): "objc ... fork() was called ... Crashing instead". RQ forks a work horse per job, so on macOS the
# worker restarts itself once with the documented opt-out set before anything is imported. No effect on Linux.
if (__name__ == "__main__" and sys.platform == "darwin"
        and os.environ.get("OBJC_DISABLE_INITIALIZE_FORK_SAFETY") != "YES"):  # pragma: no cover - macOS dev only
    os.environ["OBJC_DISABLE_INITIALIZE_FORK_SAFETY"] = "YES"
    os.execv(sys.executable, [sys.executable, "-m", "app.worker", *sys.argv[1:]])  # noqa: S606 - fixed argv, same interpreter

from rq import Worker  # noqa: E402

from app.config import get_settings
from app.infra import QUEUES, get_queue, get_redis
from app.observability import log, setup_logging, setup_tracing


def main() -> None:
    setup_logging("worker")
    setup_tracing(None, "aidash-worker")
    get_settings()
    from app.engine.analytics.duck import close, execute

    execute("SELECT 1")  # fail fast if the analytics engine is misconfigured
    close()  # RQ forks a work horse per job; DuckDB threads must not exist in the parent at fork time
    names = sys.argv[1:] or list(QUEUES)
    queues = [get_queue(n) for n in names]
    log.info("worker_starting", queues=names)
    Worker(queues, connection=get_redis()).work(with_scheduler=False)


if __name__ == "__main__":
    main()
