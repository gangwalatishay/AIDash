"""Object storage abstraction (local filesystem or S3).

* Raw uploads and export artifacts are encrypted by the application (AES-256-GCM, per-tenant key)
  before they are written, independent of any storage-level encryption.
* Parquet files are encrypted by DuckDB's Parquet modular encryption (per-tenant key).
* With S3 the bucket additionally uses SSE-KMS/SSE-S3, and analytics nodes keep a local LRU cache
  of Parquet files so DuckDB can scan them efficiently.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import IO

from app.config import get_settings
from app.security.crypto import decrypt_stream, derive_key, encrypt_stream


def _safe_key(key: str) -> str:
    if ".." in key.split("/") or key.startswith("/"):
        raise ValueError("invalid storage key")
    return key


class Storage(ABC):
    @abstractmethod
    def put_file(self, key: str, path: str) -> None: ...

    @abstractmethod
    def get_file(self, key: str, path: str) -> None: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def delete_prefix(self, prefix: str) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    def local_path(self, key: str) -> str | None:
        """Return a local filesystem path if the backend stores objects locally."""
        return None

    def healthcheck(self) -> bool:
        return True


class LocalStorage(Storage):
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _p(self, key: str) -> Path:
        p = (self.root / _safe_key(key)).resolve()
        if not str(p).startswith(str(self.root)):
            raise ValueError("invalid storage key")
        return p

    def put_file(self, key: str, path: str) -> None:
        dst = self._p(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        shutil.copyfile(path, tmp)
        os.replace(tmp, dst)  # atomic publish

    def get_file(self, key: str, path: str) -> None:
        shutil.copyfile(self._p(key), path)

    def delete(self, key: str) -> None:
        self._p(key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> None:
        p = self._p(prefix)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)

    def exists(self, key: str) -> bool:
        return self._p(key).exists()

    def local_path(self, key: str) -> str | None:
        return str(self._p(key))

    def healthcheck(self) -> bool:
        return self.root.exists() and os.access(self.root, os.W_OK)


class S3Storage(Storage):
    def __init__(self) -> None:
        import boto3

        s = get_settings()
        self.bucket = s.s3_bucket
        self.kms = s.s3_kms_key_id
        self.client = boto3.client("s3", region_name=s.s3_region, endpoint_url=s.s3_endpoint_url)

    def _extra(self) -> dict:
        if self.kms:
            return {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms}
        return {"ServerSideEncryption": "AES256"}

    def put_file(self, key: str, path: str) -> None:
        self.client.upload_file(path, self.bucket, _safe_key(key), ExtraArgs=self._extra())

    def get_file(self, key: str, path: str) -> None:
        self.client.download_file(self.bucket, _safe_key(key), path)

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=_safe_key(key))

    def delete_prefix(self, prefix: str) -> None:
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=_safe_key(prefix)):
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objs})

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:  # noqa: BLE001
            return False

    def healthcheck(self) -> bool:
        try:
            self.client.head_bucket(Bucket=self.bucket)
            return True
        except Exception:  # noqa: BLE001
            return False


@lru_cache
def get_storage() -> Storage:
    s = get_settings()
    if s.storage_backend == "s3":
        return S3Storage()
    return LocalStorage(s.storage_local_path)


# ---------------------------------------------------------------- encrypted blobs


def put_encrypted(key: str, src_path: str, org_id: str) -> None:
    k = derive_key("blob", org_id)
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        with open(src_path, "rb") as src:
            encrypt_stream(src, tmp, k)
    try:
        get_storage().put_file(key, tmp.name)
    finally:
        os.unlink(tmp.name)


@contextmanager
def open_decrypted(key: str, org_id: str, suffix: str = "") -> Iterator[str]:
    """Decrypt an object into a private temp file; yields its path; deletes it afterwards."""
    k = derive_key("blob", org_id)
    storage = get_storage()
    fd, plain = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    os.chmod(plain, 0o600)
    try:
        local = storage.local_path(key)
        enc_path = local
        tmp_enc = None
        if local is None:
            fd2, tmp_enc = tempfile.mkstemp()
            os.close(fd2)
            storage.get_file(key, tmp_enc)
            enc_path = tmp_enc
        assert enc_path is not None
        with open(enc_path, "rb") as src, open(plain, "wb") as out:
            for block in decrypt_stream(src, k):
                out.write(block)
        if tmp_enc:
            os.unlink(tmp_enc)
        yield plain
    finally:
        if os.path.exists(plain):
            os.unlink(plain)


def read_decrypted_bytes(key: str, org_id: str) -> bytes:
    with open_decrypted(key, org_id) as p, open(p, "rb") as fh:
        return fh.read()


# ---------------------------------------------------------------- parquet access for DuckDB

_cache_lock = threading.Lock()


def parquet_path(key: str) -> str:
    """Return a local path DuckDB can scan for a parquet object (download+cache for S3)."""
    storage = get_storage()
    local = storage.local_path(key)
    if local is not None:
        return local
    s = get_settings()
    cache_root = Path(s.analytics_cache_dir)
    dst = cache_root / _safe_key(key)
    if dst.exists():
        os.utime(dst)
        return str(dst)
    with _cache_lock:
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = str(dst) + f".{os.getpid()}.part"
            storage.get_file(key, tmp)
            os.replace(tmp, dst)
            _evict_cache(cache_root, int(s.analytics_cache_max_gb * 1024**3))
    return str(dst)


def _evict_cache(root: Path, max_bytes: int) -> None:
    files = [(p.stat().st_atime, p.stat().st_size, p) for p in root.rglob("*.parquet")]
    total = sum(f[1] for f in files)
    for _, size, p in sorted(files):
        if total <= max_bytes:
            break
        p.unlink(missing_ok=True)
        total -= size


def write_temp_file(fp: IO[bytes], suffix: str = "") -> str:
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "wb") as out:
        shutil.copyfileobj(fp, out, 1024 * 1024)
    os.chmod(path, 0o600)
    return path
