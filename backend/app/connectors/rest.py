"""Generic REST/JSON API connector: one endpoint, optional bearer/API-key auth, records at a JSON path, page /
offset / next-link pagination, optional incremental pulls (send the last cursor value as a query parameter)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.config import get_settings
from app.connectors.base import ConfigField, Connector, ConnectorError, CsvSink, check_host, flatten

MAX_PAGES = 1000
MAX_PAGE_BYTES = 50 * 1024 * 1024


def dig(obj: Any, path: str) -> Any:
    cur = obj
    for part in [p for p in (path or "").split(".") if p]:
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def records_of(body: Any, path: str) -> list[Any]:
    if path:
        found = dig(body, path)
        if not isinstance(found, list):
            raise ConnectorError(f"No list of records at '{path}' in the response.")
        return found
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        lists = [v for v in body.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    raise ConnectorError("Couldn't find the records in the response; set 'Records path' (for example data.items).")


class RestJson(Connector):
    key = "rest_json"
    label = "REST API (JSON)"
    category = "api"
    description = ("Pull records from any HTTPS JSON API: point-of-sale, e-commerce, ERP or CRM systems that expose an "
                   "API. Read-only GET requests.")
    supports_incremental = True
    fields = [
        ConfigField("base_url", "Base URL", "url", help="e.g. https://api.example.com"),
        ConfigField("path", "Endpoint path", required=False, help="e.g. /v1/orders"),
        ConfigField("auth", "Authentication", "select", options=["none", "bearer", "api_key_header"], default="none"),
        ConfigField("header_name", "API key header", required=False, default="X-API-Key"),
        ConfigField("token", "Token / API key", "password", required=False, secret=True),
        ConfigField("records_path", "Records path", required=False, help="Dot path to the list of records, e.g. data.items"),
        ConfigField("pagination", "Pagination", "select", options=["none", "page", "offset", "next_url"], default="none"),
        ConfigField("page_param", "Page / offset parameter", required=False, default="page"),
        ConfigField("page_size_param", "Page size parameter", required=False, default="per_page"),
        ConfigField("page_size", "Page size", "number", required=False, default=100),
        ConfigField("next_path", "Next-page link path", required=False, help="For next_url pagination, e.g. links.next"),
        ConfigField("incremental_param", "Incremental parameter", required=False,
                    help="Query parameter that takes the last cursor value, e.g. updated_since"),
        ConfigField("cursor_field", "Cursor field", required=False, help="Record field that increases, e.g. updated_at"),
    ]

    def validate(self, config: dict[str, Any], secrets: dict[str, Any]) -> None:
        super().validate(config, secrets)
        u = urlparse(str(config.get("base_url") or ""))
        allow_http = get_settings().connectors_allow_private
        if u.scheme not in ("https",) + (("http",) if allow_http else ()) or not u.hostname:
            raise ConnectorError("Base URL must be an https:// address.")
        if config.get("auth", "none") != "none" and not secrets.get("token"):
            raise ConnectorError("A token is required for this authentication type.")

    def _url(self, config: dict[str, Any]) -> str:
        base = str(config["base_url"]).rstrip("/") + "/"
        return urljoin(base, str(config.get("path") or "").lstrip("/"))

    def _headers(self, config: dict[str, Any], secrets: dict[str, Any]) -> dict[str, str]:
        h = {"Accept": "application/json", "User-Agent": "AIDash-connector/1.0"}
        auth = config.get("auth", "none")
        if auth == "bearer":
            h["Authorization"] = f"Bearer {secrets['token']}"
        elif auth == "api_key_header":
            h[str(config.get("header_name") or "X-API-Key")] = str(secrets["token"])
        return h

    def _get(self, client: httpx.Client, url: str, host: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
        if urlparse(url).hostname != host:
            raise ConnectorError("Pagination tried to leave the configured host; refusing.")
        try:
            with client.stream("GET", url, params=params, headers=headers) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    raise ConnectorError("The API answered with a redirect; use the final URL as the base URL.")
                if r.status_code in (401, 403):
                    raise ConnectorError(f"The API refused the credentials (HTTP {r.status_code}).")
                if r.status_code >= 400:
                    raise ConnectorError(f"The API returned HTTP {r.status_code}.")
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_PAGE_BYTES:
                        raise ConnectorError("A response page is larger than 50 MB.")
        except httpx.TimeoutException as e:
            raise ConnectorError("The API did not respond in time.") from e
        except httpx.HTTPError as e:
            raise ConnectorError(f"Couldn't reach the API ({type(e).__name__}).") from e
        import json

        try:
            return json.loads(bytes(buf))
        except ValueError as e:
            raise ConnectorError("The API response is not JSON.") from e

    def streams(self, config: dict[str, Any], secrets: dict[str, Any]) -> list[dict[str, Any]]:
        self.validate(config, secrets)
        url = self._url(config)
        host = urlparse(url).hostname or ""
        check_host(host)
        with httpx.Client(timeout=get_settings().connector_timeout_s, follow_redirects=False) as c:
            body = self._get(c, url, host, self._page_params(config, 0), self._headers(config, secrets))
        recs = records_of(body, str(config.get("records_path") or ""))
        sample = flatten(recs[0]) if recs and isinstance(recs[0], dict) else {}
        return [{"name": "records", "label": str(config.get("path") or url), "sample_fields": list(sample)[:30]}]

    def _page_params(self, config: dict[str, Any], i: int) -> dict[str, Any]:
        mode = config.get("pagination", "none")
        size = int(config.get("page_size") or 100)
        if mode == "page":
            return {str(config.get("page_param") or "page"): i + 1, str(config.get("page_size_param") or "per_page"): size}
        if mode == "offset":
            return {str(config.get("page_param") or "offset"): i * size, str(config.get("page_size_param") or "limit"): size}
        return {}

    def extract(self, config: dict[str, Any], secrets: dict[str, Any], stream: str, dest: str,
                cursor: Any = None) -> dict[str, Any]:
        self.validate(config, secrets)
        url = self._url(config)
        host = urlparse(url).hostname or ""
        check_host(host)
        headers = self._headers(config, secrets)
        extra = {}
        if cursor is not None and config.get("incremental_param"):
            extra[str(config["incremental_param"])] = cursor
        cursor_field = str(config.get("cursor_field") or "")
        new_cursor = cursor
        sink = CsvSink(dest)
        mode = config.get("pagination", "none")
        next_url: str | None = url
        size = int(config.get("page_size") or 100)
        try:
            with httpx.Client(timeout=get_settings().connector_timeout_s, follow_redirects=False) as c:
                for i in range(MAX_PAGES):
                    params = {**extra, **(self._page_params(config, i) if mode in ("page", "offset") else {})}
                    body = self._get(c, next_url or url, host, params if (i == 0 or mode != "next_url") else {}, headers)
                    recs = records_of(body, str(config.get("records_path") or ""))
                    for r in recs:
                        sink.add(r if isinstance(r, dict) else {"value": r})
                        if cursor_field and isinstance(r, dict) and r.get(cursor_field) is not None:
                            v = r[cursor_field]
                            if new_cursor is None or str(v) > str(new_cursor):
                                new_cursor = v
                    if mode == "none" or not recs:
                        break
                    if mode == "next_url":
                        nxt = dig(body, str(config.get("next_path") or "next"))
                        if not nxt:
                            break
                        next_url = urljoin(url, str(nxt))
                    elif len(recs) < size:
                        break
                else:
                    raise ConnectorError(f"Stopped after {MAX_PAGES} pages; narrow the request.")
        finally:
            sink.close()
        return {"rows": sink.rows, "columns": sink.columns, "cursor": new_cursor}
