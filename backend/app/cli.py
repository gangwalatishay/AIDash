"""Operational commands.

python -m app.cli migrate                    # apply database migrations (alembic upgrade head)
python -m app.cli install-duckdb-extensions  # pre-install DuckDB httpfs (crypto) for offline use
python -m app.cli seed [--email E] [--password P]   # demo org with sample data (development only)
python -m app.cli dead-letters [queue]       # list failed background jobs
python -m app.cli requeue-failed [queue]     # requeue failed jobs after fixing the cause
"""

from __future__ import annotations

import argparse
import os
import sys


def migrate() -> None:
    from alembic.config import Config

    from alembic import command

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(here, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "alembic"))
    command.upgrade(cfg, "head")
    print("migrations applied")


def install_ext() -> None:
    import duckdb

    con = duckdb.connect()
    con.execute("INSTALL httpfs")
    con.execute("LOAD httpfs")
    print("duckdb httpfs installed")


def seed(email: str, password: str) -> None:
    from app.config import get_settings

    if get_settings().env == "production":
        sys.exit("refusing to seed demo data in production")
    from datetime import UTC, datetime

    from sqlalchemy import select

    from app.db import session_scope
    from app.models import Membership, Organization, Role, User, Workspace
    from app.security.passwords import hash_password
    from app.services import ingestion

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sample = os.path.join(here, "tests", "fixtures", "data", "Q3_Sales_Report.xlsx")
    if not os.path.exists(sample):
        from scripts.make_sample_data import write_sales_xlsx

        os.makedirs(os.path.dirname(sample), exist_ok=True)
        write_sales_xlsx(sample, 2000)
    with session_scope() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(email=email, name="Demo Admin", password_hash=hash_password(password), email_verified_at=datetime.now(UTC))
            db.add(user)
            db.flush()
        org = Organization(name="Demo Company", slug=f"demo-{user.id.hex[:6]}", created_by=user.id,
                           settings={"currency": "USD", "timezone": "UTC", "allow_public_sharing": True})
        db.add(org)
        db.flush()
        db.add(Membership(org_id=org.id, user_id=user.id, role=Role.admin))
        ws = Workspace(org_id=org.id, name="Sales")
        db.add(ws)
        db.flush()
        with open(sample, "rb") as fh:
            up = ingestion.receive_file(db, org_id=org.id, workspace_id=ws.id, user_id=user.id,
                                        filename="Q3_Sales_Report.xlsx", stream=fh)
        ingestion.start_ingest(db, up, user_id=user.id, sheets=["Q3 Sales"], combine=False, selection={},
                               dataset_name="Q3 Sales", mode="new", target_dataset_id=None)
        print(f"seeded org {org.id} for {email}")


def dead_letters(queue: str, requeue: bool) -> None:
    from app.infra import get_queue

    q = get_queue(queue)
    reg = q.failed_job_registry
    for jid in reg.get_job_ids():
        print(jid)
        if requeue:
            reg.requeue(jid)
    print(f"{reg.count} failed job(s) in '{queue}'" + (" (requeued)" if requeue else ""))


def healthcheck(role: str, max_age_s: float = 60.0) -> int:
    """Container healthcheck. worker: this host has a live RQ worker registered; beat: heartbeat is fresh."""
    import socket
    import time

    if role == "beat":
        from app.beat import HEARTBEAT_FILE

        try:
            age = time.time() - os.path.getmtime(HEARTBEAT_FILE)
        except OSError:
            print("beat: no heartbeat yet")
            return 1
        print(f"beat: heartbeat {age:.0f}s old")
        return 0 if age <= max_age_s else 1
    from rq import Worker

    from app.infra import get_redis

    host = socket.gethostname()
    mine = [w for w in Worker.all(connection=get_redis()) if w.hostname == host]
    print(f"worker: {len(mine)} registered on {host}")
    return 0 if mine else 1


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    sub.add_parser("install-duckdb-extensions")
    hp = sub.add_parser("healthcheck")
    hp.add_argument("role", choices=["worker", "beat"])
    sp = sub.add_parser("seed")
    sp.add_argument("--email", default="demo@aidash.local")
    sp.add_argument("--password", default="DemoPassw0rd!")
    for name in ("dead-letters", "requeue-failed"):
        p = sub.add_parser(name)
        p.add_argument("queue", nargs="?", default="ingest")
    a = ap.parse_args()
    if a.cmd == "migrate":
        migrate()
    elif a.cmd == "install-duckdb-extensions":
        install_ext()
    elif a.cmd == "seed":
        seed(a.email, a.password)
    elif a.cmd == "healthcheck":
        sys.exit(healthcheck(a.role))
    else:
        dead_letters(a.queue, a.cmd == "requeue-failed")


if __name__ == "__main__":
    main()
