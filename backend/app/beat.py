"""Scheduler process (run exactly one replica, or several - claims are row-locked).
Run: python -m app.beat

* every 30s: claim due scheduled reports
* every SYNC_POLL_INTERVAL_S: poll cloud-synced source files
* every hour: re-evaluate all alerts (time-relative conditions)
* every minute: fail versions/exports whose job died with its worker (shown as retryable)
* every minute: export queue depth / failed-job metrics; requeue nothing silently (dead letters stay
  in RQ's failed registry for inspection)"""

from __future__ import annotations

import os
import signal
import tempfile
import time

from prometheus_client import start_http_server

from app.config import get_settings
from app.infra import QUEUES, enqueue, get_queue
from app.observability import QUEUE_DEPTH, log, setup_logging, setup_tracing

_running = True


def _stop(*_: object) -> None:
    global _running
    _running = False


HEARTBEAT_FILE = os.environ.get("BEAT_HEARTBEAT_FILE", os.path.join(tempfile.gettempdir(), "aidash-beat.heartbeat"))


def heartbeat() -> None:
    """Touched every loop; `python -m app.cli healthcheck beat` fails if it goes stale (loop stuck or dead)."""
    with open(HEARTBEAT_FILE, "w") as fh:
        fh.write(str(time.time()))


def main() -> None:
    setup_logging("beat")
    setup_tracing(None, "aidash-beat")
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        start_http_server(9101)
    except OSError:
        pass
    s = get_settings()
    last = {"reports": 0.0, "sync": 0.0, "alerts": 0.0, "metrics": 0.0, "reaper": 0.0}
    log.info("beat_started")
    while _running:
        now = time.time()
        try:
            if now - last["reports"] >= 30:
                from app.services.reports import tick_job

                n = tick_job()
                if n:
                    log.info("reports_claimed", count=n)
                last["reports"] = now
            if now - last["sync"] >= s.sync_poll_interval_s:
                enqueue("app.api.integrations.sync_poll_job", queue="ingest", job_id=f"sync-poll-{int(now // s.sync_poll_interval_s)}", retries=0)
                last["sync"] = now
            if now - last["alerts"] >= 3600:
                enqueue("app.services.alerts.evaluate_all_job", queue="default", job_id=f"alerts-all-{int(now // 3600)}", retries=0)
                last["alerts"] = now
            if now - last["reaper"] >= 60:
                from app.services.ingestion import reap_orphaned_jobs

                n = reap_orphaned_jobs()
                if n:
                    log.warning("orphaned_jobs_reaped", count=n)
                last["reaper"] = now
            if now - last["metrics"] >= 60:
                for q in QUEUES:
                    queue = get_queue(q)
                    QUEUE_DEPTH.labels(q).set(len(queue))
                    failed = queue.failed_job_registry.count
                    if failed:
                        log.warning("dead_letter_jobs", queue=q, failed=failed)
                last["metrics"] = now
        except Exception:  # noqa: BLE001
            log.exception("beat_iteration_failed")
        heartbeat()
        time.sleep(2)
    log.info("beat_stopped")


if __name__ == "__main__":
    main()
