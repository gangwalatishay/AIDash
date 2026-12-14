"""End-to-end benchmark against a RUNNING stack (API + RQ worker + Postgres + Redis).

Measures what a user experiences, over HTTP:
  * upload (request incl. sanitisation, hashing, encryption at rest)
  * time from "ingest" click to dataset ready (async worker: parse, profile, type, encrypted Parquet, auto-dashboard)
  * dashboard widget query latency: cold (cache-busting filter per request) and warm (repeat), p50/p95/max
  * concurrent dashboard loads (N users opening the auto-generated dashboard at once)

Usage:
  python scripts/benchmark.py --base http://localhost:8000 FILE [FILE ...] [--concurrency 8] [--json out.json]

Every number printed is measured on the machine it runs on; nothing is extrapolated.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx


class Client:
    def __init__(self, base: str) -> None:
        self.c = httpx.Client(base_url=base, timeout=600)

    def _h(self) -> dict[str, str]:
        tok = self.c.cookies.get("aidash_csrf")
        return {"X-CSRF-Token": tok} if tok else {}

    def get(self, url: str, **kw: Any) -> httpx.Response:
        return self.c.get(url, headers=self._h(), **kw)

    def post(self, url: str, **kw: Any) -> httpx.Response:
        return self.c.post(url, headers=self._h(), **kw)


def ok(r: httpx.Response) -> Any:
    if r.status_code >= 400:
        raise SystemExit(f"{r.request.method} {r.request.url} -> {r.status_code}: {r.text[:300]}")
    return r.json()


def pct(xs: list[float], p: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def summary(xs: list[float]) -> dict[str, float]:
    return {"n": len(xs), "p50_ms": round(pct(xs, 50), 1), "p95_ms": round(pct(xs, 95), 1), "max_ms": round(max(xs), 1),
            "mean_ms": round(statistics.mean(xs), 1)}


def signup(base: str) -> tuple[Client, str, str]:
    api = Client(base)
    email = f"bench-{secrets.token_hex(4)}@example.com"
    ok(api.post("/api/auth/register", json={"email": email, "password": "Bench-pass-" + secrets.token_hex(6), "name": "Bench"}))
    org = ok(api.post("/api/orgs", json={"name": "Bench Org"}))
    org_id = org.get("organization", org).get("id") or org["id"]
    ws = ok(api.get(f"/api/orgs/{org_id}/workspaces"))
    ws_id = (ws.get("workspaces") or ws.get("items"))[0]["id"]
    return api, org_id, ws_id


def bench_file(api: Client, org: str, ws: str, path: str, concurrency: int, base: str,
               ingest_only: bool = False) -> dict[str, Any]:
    base_url = f"/api/orgs/{org}"
    out: dict[str, Any] = {"file": os.path.basename(path), "size_mb": round(os.path.getsize(path) / 1e6, 1)}
    t = time.perf_counter()
    with open(path, "rb") as fh:
        res = ok(api.post(f"{base_url}/uploads", files={"files": (os.path.basename(path), fh)}, data={"workspace_id": ws}))["results"][0]
    if not res["ok"]:
        raise SystemExit(f"upload rejected: {res}")
    up = res["upload"]
    # inspection may be async; wait for sheet detection
    while up["status"] in ("inspecting", "pending"):
        time.sleep(0.2)
        up = ok(api.get(f"{base_url}/uploads/{up['id']}"))["upload"]
    out["upload_s"] = round(time.perf_counter() - t, 2)
    sheets = [s["name"] for s in (up.get("inspection") or {}).get("sheets", [])][:1]
    t = time.perf_counter()
    versions = ok(api.post(f"{base_url}/uploads/{up['id']}/ingest", json={"sheets": sheets, "mode": "new", "dataset_name": out["file"]}))["versions"]
    ds_id, vid = versions[0]["dataset_id"], versions[0]["id"]
    while True:
        v = ok(api.get(f"{base_url}/datasets/{ds_id}/versions/{vid}"))["version"]
        if v["status"] in ("ready", "failed", "needs_mapping"):
            break
        time.sleep(0.25)
    out["ingest_to_ready_s"] = round(time.perf_counter() - t, 2)
    if v["status"] != "ready":
        raise SystemExit(f"ingest ended {v['status']}: {v.get('error')}")
    out["rows"], out["columns"] = v["row_count"], v["column_count"]
    out["worker_timings_s"] = {k: round(x, 2) for k, x in (v.get("timings") or {}).items() if isinstance(x, (int, float))}
    out["dataset_id"] = ds_id
    if ingest_only:
        return out

    dashes = ok(api.get(f"{base_url}/dashboards"))
    dash = next(d for d in (dashes.get("dashboards") or dashes.get("items")) if d.get("dataset_id") == ds_id)
    cfg = ok(api.get(f"{base_url}/dashboards/{dash['id']}"))["dashboard"]["config"]
    widgets = [w for w in cfg["widgets"] if w.get("query") and w["type"] not in ("text",)]
    out["widgets"] = len(widgets)
    # a categorical field to vary filters on, so each "cold" request misses the result cache
    schema = v.get("schema") or []
    cat = next((c["name"] for c in schema if c.get("type") in ("category", "country", "text")), None)
    vals = ok(api.get(f"{base_url}/datasets/{ds_id}/fields/{cat}/values"))["values"] if cat else []
    vals = [x["value"] if isinstance(x, dict) else x for x in vals][:40]

    def q(w: dict[str, Any], filt: list[dict[str, Any]] | None = None, expect_cached: bool | None = None) -> float:
        spec = dict(w["query"])
        if filt:
            spec["filters"] = list(spec.get("filters") or []) + filt
        t0 = time.perf_counter()
        body = ok(api.post(f"{base_url}/datasets/{ds_id}/query", json={"type": w["type"], "spec": spec}))
        ms = (time.perf_counter() - t0) * 1000
        if expect_cached is not None and body.get("cached") is not expect_cached:
            raise SystemExit(f"expected cached={expect_cached} but server said {body.get('cached')} for {w['id']}")
        return ms

    # "uncached": result-cache miss verified via the server's `cached` flag (DuckDB still benefits from the OS page cache)
    cold = [q(w, [{"field": cat, "op": "not_in", "values": [vals[i % len(vals)] if vals else None, f"__bench{i}"]}],
              expect_cached=False) for i, w in enumerate(widgets * 3)]
    for w in widgets:
        q(w)  # populate the result cache
    warm = [q(w, expect_cached=True) for w in widgets * 3]
    out["filter_field"] = cat
    out["query_uncached"] = summary(cold)
    out["query_cached"] = summary(warm)

    # concurrent dashboard opens: each user loads every widget of the dashboard in parallel (like the browser does)
    def open_dashboard(i: int) -> float:
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=6) as ex:  # browsers use ~6 connections per origin
            list(ex.map(lambda w: q(w, [{"field": cat, "op": "not_in", "values": [f"__c{i}"]}], expect_cached=False), widgets))
        return (time.perf_counter() - t0) * 1000

    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        loads = list(ex.map(open_dashboard, range(concurrency * 2)))
    out[f"dashboard_full_load_x{concurrency}_concurrent"] = summary(loads)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--json")
    ap.add_argument("--repeat", type=int, default=1, help="ingest each file N times and report P50/P95 end-to-end")
    ap.add_argument("--ingest-only", action="store_true")
    a = ap.parse_args()
    api, org, ws = signup(a.base)
    report: dict[str, Any] = {
        "machine": {"platform": platform.platform(), "cpus": os.cpu_count(), "python": platform.python_version()},
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "results": [],
    }
    for f in a.files:
        runs = [bench_file(api, org, ws, f, a.concurrency, a.base, ingest_only=a.ingest_only or i > 0)
                for i in range(a.repeat)]
        r = runs[0]
        if a.repeat > 1:
            e2e = [(x["upload_s"] + x["ingest_to_ready_s"]) * 1000 for x in runs]
            r["upload_plus_ingest_repeated"] = summary(e2e)
        print(json.dumps(r, indent=2))
        report["results"].append(r)
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(report, fh, indent=2)


if __name__ == "__main__":
    main()
