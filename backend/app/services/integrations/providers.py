"""Cloud storage connectors using the providers' real OAuth 2.0 + REST APIs.

* Google Drive: OAuth (offline access, drive.readonly scope), Drive v3 files.list / get(alt=media) /
  export (native Google Sheets are exported as .xlsx).
* Microsoft (OneDrive + SharePoint): OAuth v2 (Files.Read.All, Sites.Read.All, offline_access),
  Microsoft Graph drive search / item content.

Tokens are stored encrypted (AES-256-GCM). Connectors are only offered when client credentials
are configured; otherwise the UI shows a disabled state with setup instructions."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import get_settings
from app.security.crypto import decrypt_secret, encrypt_secret

SPREADSHEET_MIME = {
    "text/csv", "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.google-apps.spreadsheet",
}


class IntegrationError(Exception):
    pass


class Provider:
    key: str
    label: str

    def configured(self) -> bool:
        raise NotImplementedError
    def auth_url(self, state: str) -> str:
        raise NotImplementedError
    def exchange(self, code: str) -> dict[str, Any]:
        raise NotImplementedError
    def refresh(self, tokens: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError
    def account_email(self, tokens: dict[str, Any]) -> str | None:
        raise NotImplementedError
    def list_files(self, tokens: dict[str, Any], query: str | None) -> list[dict[str, Any]]:
        raise NotImplementedError
    def file_meta(self, tokens: dict[str, Any], file_id: str) -> dict[str, Any]:
        raise NotImplementedError
    def download(self, tokens: dict[str, Any], file_id: str, dest: str) -> str:
        raise NotImplementedError

    @staticmethod
    def redirect_uri(key: str) -> str:
        return f"{get_settings().api_base_url}/api/integrations/callback/{key}"


def _expiry(tok: dict[str, Any]) -> dict[str, Any]:
    tok = dict(tok)
    tok["expires_at"] = (datetime.now(UTC) + timedelta(seconds=int(tok.get("expires_in", 3600)) - 60)).isoformat()
    return tok


class GoogleDrive(Provider):
    key, label = "google_drive", "Google Drive"
    AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN = "https://oauth2.googleapis.com/token"
    API = "https://www.googleapis.com/drive/v3"

    def _creds(self) -> tuple[str, str]:
        s = get_settings()
        return s.google_drive_client_id or s.oidc_google_client_id or "", s.google_drive_client_secret or s.oidc_google_client_secret or ""

    def configured(self) -> bool:
        return all(self._creds())

    def auth_url(self, state: str) -> str:
        cid, _ = self._creds()
        return self.AUTH + "?" + urlencode({
            "client_id": cid, "redirect_uri": self.redirect_uri(self.key), "response_type": "code",
            "scope": "https://www.googleapis.com/auth/drive.readonly openid email", "access_type": "offline",
            "prompt": "consent", "state": state, "include_granted_scopes": "true"})

    def exchange(self, code: str) -> dict[str, Any]:
        cid, sec = self._creds()
        r = httpx.post(self.TOKEN, data={"code": code, "client_id": cid, "client_secret": sec,
                                         "redirect_uri": self.redirect_uri(self.key), "grant_type": "authorization_code"}, timeout=20)
        if r.status_code >= 300:
            raise IntegrationError("Google rejected the authorization code.")
        return _expiry(r.json())

    def refresh(self, tokens: dict[str, Any]) -> dict[str, Any]:
        cid, sec = self._creds()
        r = httpx.post(self.TOKEN, data={"client_id": cid, "client_secret": sec, "grant_type": "refresh_token",
                                         "refresh_token": tokens.get("refresh_token")}, timeout=20)
        if r.status_code >= 300:
            raise IntegrationError("Google access was revoked; reconnect Google Drive.")
        new = _expiry(r.json())
        new.setdefault("refresh_token", tokens.get("refresh_token"))
        return new

    def _h(self, tokens: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": f"Bearer {tokens['access_token']}"}

    def account_email(self, tokens: dict[str, Any]) -> str | None:
        r = httpx.get(f"{self.API}/about", params={"fields": "user(emailAddress)"}, headers=self._h(tokens), timeout=20)
        return r.json().get("user", {}).get("emailAddress") if r.status_code < 300 else None

    def list_files(self, tokens: dict[str, Any], query: str | None) -> list[dict[str, Any]]:
        mimes = " or ".join(f"mimeType='{m}'" for m in SPREADSHEET_MIME)
        q = f"({mimes}) and trashed=false"
        if query:
            q += " and name contains '" + query.replace("\\", "\\\\").replace("'", "\\'") + "'"
        r = httpx.get(f"{self.API}/files", headers=self._h(tokens), timeout=20, params={
            "q": q, "pageSize": 100, "orderBy": "modifiedTime desc", "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true", "fields": "files(id,name,mimeType,modifiedTime,size)"})
        if r.status_code >= 300:
            raise IntegrationError(f"Google Drive returned HTTP {r.status_code}")
        return [{"id": f["id"], "name": f["name"], "modified": f.get("modifiedTime"), "size": int(f.get("size") or 0),
                 "mime": f.get("mimeType")} for f in r.json().get("files", [])]

    def file_meta(self, tokens: dict[str, Any], file_id: str) -> dict[str, Any]:
        r = httpx.get(f"{self.API}/files/{file_id}", headers=self._h(tokens), timeout=20,
                      params={"fields": "id,name,mimeType,modifiedTime,size,md5Checksum", "supportsAllDrives": "true"})
        if r.status_code >= 300:
            raise IntegrationError(f"Google Drive returned HTTP {r.status_code}")
        j = r.json()
        return {"id": j["id"], "name": j["name"], "modified": j.get("modifiedTime"), "mime": j.get("mimeType"),
                "etag": j.get("md5Checksum") or j.get("modifiedTime")}

    def download(self, tokens: dict[str, Any], file_id: str, dest: str) -> str:
        meta = self.file_meta(tokens, file_id)
        name = meta["name"]
        if meta["mime"] == "application/vnd.google-apps.spreadsheet":
            url = f"{self.API}/files/{file_id}/export"
            params = {"mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
            name = name + ".xlsx"
        else:
            url, params = f"{self.API}/files/{file_id}", {"alt": "media", "supportsAllDrives": "true"}
        _stream(url, self._h(tokens), params, dest)
        return name


class Microsoft(Provider):
    key, label = "microsoft", "OneDrive & SharePoint"
    API = "https://graph.microsoft.com/v1.0"
    SCOPE = "offline_access openid email Files.Read.All Sites.Read.All User.Read"

    def _creds(self) -> tuple[str, str, str]:
        s = get_settings()
        return (s.microsoft_graph_client_id or s.oidc_microsoft_client_id or "",
                s.microsoft_graph_client_secret or s.oidc_microsoft_client_secret or "", s.microsoft_graph_tenant)

    def configured(self) -> bool:
        cid, sec, _ = self._creds()
        return bool(cid and sec)

    def _base(self) -> str:
        return f"https://login.microsoftonline.com/{self._creds()[2]}/oauth2/v2.0"

    def auth_url(self, state: str) -> str:
        return self._base() + "/authorize?" + urlencode({
            "client_id": self._creds()[0], "response_type": "code", "redirect_uri": self.redirect_uri(self.key),
            "scope": self.SCOPE, "state": state, "prompt": "select_account"})

    def exchange(self, code: str) -> dict[str, Any]:
        cid, sec, _ = self._creds()
        r = httpx.post(self._base() + "/token", data={"client_id": cid, "client_secret": sec, "code": code,
                                                      "redirect_uri": self.redirect_uri(self.key),
                                                      "grant_type": "authorization_code", "scope": self.SCOPE}, timeout=20)
        if r.status_code >= 300:
            raise IntegrationError("Microsoft rejected the authorization code.")
        return _expiry(r.json())

    def refresh(self, tokens: dict[str, Any]) -> dict[str, Any]:
        cid, sec, _ = self._creds()
        r = httpx.post(self._base() + "/token", data={"client_id": cid, "client_secret": sec, "grant_type": "refresh_token",
                                                      "refresh_token": tokens.get("refresh_token"), "scope": self.SCOPE}, timeout=20)
        if r.status_code >= 300:
            raise IntegrationError("Microsoft access was revoked; reconnect OneDrive/SharePoint.")
        return _expiry(r.json())

    def _h(self, tokens: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": f"Bearer {tokens['access_token']}"}

    def account_email(self, tokens: dict[str, Any]) -> str | None:
        r = httpx.get(f"{self.API}/me", headers=self._h(tokens), timeout=20)
        if r.status_code >= 300:
            return None
        j = r.json()
        return j.get("mail") or j.get("userPrincipalName")

    def list_files(self, tokens: dict[str, Any], query: str | None) -> list[dict[str, Any]]:
        """Searches the user's OneDrive and the SharePoint document libraries they can access."""
        files: list[dict[str, Any]] = []
        q = (query or "xlsx").replace("'", "''")
        r = httpx.get(f"{self.API}/me/drive/root/search(q='{q}')", headers=self._h(tokens), timeout=20,
                      params={"$top": 100, "$select": "id,name,lastModifiedDateTime,size,parentReference,file"})
        if r.status_code < 300:
            files += [self._f(x, "OneDrive") for x in r.json().get("value", []) if _is_sheet(x.get("name", ""))]
        body = {"requests": [{"entityTypes": ["driveItem"], "query": {"queryString": f"{query or ''} (filetype:xlsx OR filetype:xls OR filetype:csv)"},
                              "from": 0, "size": 50}]}
        r2 = httpx.post(f"{self.API}/search/query", headers=self._h(tokens), json=body, timeout=20)
        if r2.status_code < 300:
            for c in r2.json().get("value", []):
                for hc in c.get("hitsContainers", []):
                    for h in hc.get("hits", []):
                        res = h.get("resource", {})
                        drive = (res.get("parentReference") or {}).get("driveId")
                        if drive and res.get("id") and not any(f["id"].endswith(res["id"]) for f in files):
                            files.append({**self._f(res, "SharePoint"), "id": f"{drive}:{res['id']}"})
        if r.status_code >= 300 and r2.status_code >= 300:
            raise IntegrationError(f"Microsoft Graph returned HTTP {r.status_code}")
        return files

    def _f(self, x: dict[str, Any], src: str) -> dict[str, Any]:
        drive = (x.get("parentReference") or {}).get("driveId")
        return {"id": f"{drive}:{x['id']}" if drive else x["id"], "name": x.get("name"), "modified": x.get("lastModifiedDateTime"),
                "size": x.get("size"), "source": src}

    def _item_url(self, file_id: str) -> str:
        if ":" in file_id:
            drive, item = file_id.split(":", 1)
            return f"{self.API}/drives/{drive}/items/{item}"
        return f"{self.API}/me/drive/items/{file_id}"

    def file_meta(self, tokens: dict[str, Any], file_id: str) -> dict[str, Any]:
        r = httpx.get(self._item_url(file_id), headers=self._h(tokens), timeout=20)
        if r.status_code >= 300:
            raise IntegrationError(f"Microsoft Graph returned HTTP {r.status_code}")
        j = r.json()
        return {"id": file_id, "name": j.get("name"), "modified": j.get("lastModifiedDateTime"), "etag": j.get("eTag")}

    def download(self, tokens: dict[str, Any], file_id: str, dest: str) -> str:
        meta = self.file_meta(tokens, file_id)
        _stream(self._item_url(file_id) + "/content", self._h(tokens), {}, dest)
        return meta["name"]


def _is_sheet(name: str) -> bool:
    return name.lower().endswith((".xlsx", ".xls", ".csv"))


def _stream(url: str, headers: dict[str, str], params: dict[str, Any], dest: str) -> None:
    limit = get_settings().max_upload_bytes
    with httpx.stream("GET", url, headers=headers, params=params, timeout=120, follow_redirects=True) as r:
        if r.status_code >= 300:
            raise IntegrationError(f"Download failed with HTTP {r.status_code}")
        total = 0
        with open(dest, "wb") as fh:
            for chunk in r.iter_bytes(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    raise IntegrationError("The file exceeds the upload size limit.")
                fh.write(chunk)


PROVIDERS: dict[str, Provider] = {"google_drive": GoogleDrive(), "microsoft": Microsoft()}


def load_tokens(enc: str) -> dict[str, Any]:
    return json.loads(decrypt_secret(enc))


def dump_tokens(tokens: dict[str, Any]) -> str:
    keep = {k: tokens.get(k) for k in ("access_token", "refresh_token", "expires_at", "scope", "token_type")}
    return encrypt_secret(json.dumps(keep))


def fresh_tokens(provider: Provider, enc: str) -> tuple[dict[str, Any], str | None]:
    """Return valid tokens, refreshing if expired. Second item is the new encrypted blob if refreshed."""
    tokens = load_tokens(enc)
    exp = tokens.get("expires_at")
    if exp and datetime.fromisoformat(exp) > datetime.now(UTC):
        return tokens, None
    tokens = provider.refresh(tokens)
    return tokens, dump_tokens(tokens)
