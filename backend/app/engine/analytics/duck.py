"""DuckDB execution layer: one in-process analytical database per worker process, thread-local
cursors, per-tenant Parquet decryption keys, resource limits and query timeouts."""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import duckdb

from app.config import get_settings
from app.security.crypto import tenant_parquet_key


class QueryTimeout(Exception):
    pass


class QueryError(Exception):
    """User-facing analytical query error."""


_db_lock = threading.Lock()
_db: duckdb.DuckDBPyConnection | None = None
_db_pid: int | None = None
_local = threading.local()


def close() -> None:
    """Close this process's DuckDB instance (and its worker threads). Call before forking, e.g. in
    the RQ parent after its start-up self-check: a DuckDB thread pool does not survive fork(), and a
    child that inherits a live instance can spin forever in the task scheduler."""
    global _db, _db_pid, _local
    with _db_lock:
        if _db is not None and _db_pid == os.getpid():
            try:
                _db.close()
            except duckdb.Error:
                pass
        _db, _db_pid = None, None
        _local = threading.local()


def _after_fork_in_child() -> None:
    # Never touch the inherited instance (its threads do not exist here); just forget it.
    global _db, _db_pid, _local, _db_lock
    _db, _db_pid, _local, _db_lock = None, None, threading.local(), threading.Lock()


os.register_at_fork(after_in_child=_after_fork_in_child)


def _database() -> duckdb.DuckDBPyConnection:
    global _db, _db_pid
    if _db is not None and _db_pid != os.getpid():
        _after_fork_in_child()
    if _db is None:
        with _db_lock:
            if _db is None:
                s = get_settings()
                con = duckdb.connect(database=":memory:", config={
                    "memory_limit": s.duckdb_memory_limit,
                    "threads": s.duckdb_threads,
                    "autoinstall_known_extensions": False,
                    "autoload_known_extensions": False,
                })
                con.execute("SET preserve_insertion_order = true")
                # httpfs provides the OpenSSL crypto module required to write securely encrypted
                # Parquet. It is pre-installed in the container image (never auto-downloaded at runtime).
                try:
                    con.execute("LOAD httpfs")
                except duckdb.Error as e:
                    raise RuntimeError(
                        "DuckDB httpfs extension is not installed; run `python -m app.cli install-duckdb-extensions`"
                    ) from e
                # Lock down: no network/file access beyond what the engine itself requests.
                con.execute("SET enable_http_metadata_cache = false")
                _db, _db_pid = con, os.getpid()
    return _db


def _cursor() -> tuple[duckdb.DuckDBPyConnection, set[str]]:
    cur = getattr(_local, "cur", None)
    if cur is None:
        cur = _database().cursor()
        _local.cur = cur
        _local.keys = set()
    return cur, _local.keys


def quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def quote_literal(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _ensure_key(cur: duckdb.DuckDBPyConnection, keys: set[str], org_id: str) -> str:
    name, key = tenant_parquet_key(org_id)
    if name not in keys:
        cur.execute(f"PRAGMA add_parquet_key({quote_literal(name)}, {quote_literal(key)})")
        keys.add(name)
    return name


def parquet_source(path: str, org_id: str) -> str:
    """SQL table expression scanning an encrypted parquet file of a tenant."""
    cur, keys = _cursor()
    name = _ensure_key(cur, keys, org_id)
    return f"read_parquet({quote_literal(path)}, encryption_config={{footer_key: {quote_literal(name)}}})"


@dataclass
class Result:
    columns: list[str]
    types: list[str]
    rows: list[tuple[Any, ...]]
    elapsed_ms: float


def execute(sql: str, params: list[Any] | None = None, org_id: str | None = None,
            timeout_s: float | None = None) -> Result:
    cur, keys = _cursor()
    if org_id:
        _ensure_key(cur, keys, org_id)
    timeout = timeout_s if timeout_s is not None else get_settings().query_timeout_s
    timed_out = threading.Event()

    def _interrupt() -> None:
        timed_out.set()
        cur.interrupt()

    timer = threading.Timer(timeout, _interrupt)
    t0 = time.perf_counter()
    timer.start()
    try:
        rel = cur.execute(sql, params or [])
        rows = rel.fetchall()
        desc = rel.description or []
    except duckdb.InterruptException as e:
        raise QueryTimeout(f"Query exceeded the {timeout:.0f}s time limit") from e
    except duckdb.Error as e:
        if timed_out.is_set():
            raise QueryTimeout(f"Query exceeded the {timeout:.0f}s time limit") from e
        raise QueryError(_clean_error(str(e))) from e
    finally:
        timer.cancel()
    return Result(
        columns=[d[0] for d in desc],
        types=[str(d[1]) for d in desc],
        rows=rows,
        elapsed_ms=(time.perf_counter() - t0) * 1000,
    )


def execute_arrow(sql: str, params: list[Any] | None = None, org_id: str | None = None):
    cur, keys = _cursor()
    if org_id:
        _ensure_key(cur, keys, org_id)
    try:
        rel = cur.execute(sql, params or [])
        return rel.to_arrow_table()  # duckdb>=1.4 API
    except duckdb.Error as e:
        raise QueryError(_clean_error(str(e))) from e


def copy_to_encrypted_parquet(select_sql: str, out_path: str, org_id: str, params: list[Any] | None = None) -> None:
    cur, keys = _cursor()
    name = _ensure_key(cur, keys, org_id)
    cur.execute(
        f"COPY ({select_sql}) TO {quote_literal(out_path)} "
        f"(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880, ENCRYPTION_CONFIG {{footer_key: {quote_literal(name)}}})",
        params or [],
    )


def _clean_error(msg: str) -> str:
    # Avoid leaking file paths / keys into user-facing errors
    first = msg.split("\n")[0]
    first = re.sub(r"'[^']*\.parquet'", "'<dataset>'", first)
    first = re.sub(r"footer_key[^}]*", "footer_key", first)
    return first[:400]
