"""Cryptographic helpers: AES-256-GCM streaming encryption, per-tenant key derivation,
random tokens, token hashing and HMAC-signed short-lived payloads."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from collections.abc import Iterator
from typing import IO, Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import get_settings

MAGIC = b"AIDENC1"
CHUNK = 1024 * 1024


def derive_key(purpose: str, tenant: str | None = None) -> bytes:
    """Derive a 256-bit key from the master key for a purpose (and optionally a tenant)."""
    info = f"aidash:{purpose}:{tenant or '-'}".encode()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"aidash-kdf-v1", info=info).derive(
        get_settings().master_key
    )


def tenant_parquet_key(org_id: str) -> tuple[str, str]:
    """Return (key_name, base64_key) for DuckDB parquet modular encryption for a tenant."""
    key = derive_key("parquet", str(org_id))
    name = "k_" + hashlib.sha256(str(org_id).encode()).hexdigest()[:24]
    return name, base64.b64encode(key).decode()


def encrypt_stream(src: IO[bytes], dst: IO[bytes], key: bytes) -> None:
    """Chunked AES-256-GCM: header | (len|nonce|ciphertext+tag)* . Each chunk is bound to its
    index via associated data so chunks cannot be reordered or truncated undetected."""
    aes = AESGCM(key)
    dst.write(MAGIC)
    idx = 0
    while True:
        block = src.read(CHUNK)
        final = len(block) < CHUNK
        nonce = os.urandom(12)
        aad = struct.pack(">QB", idx, 1 if final else 0)
        ct = aes.encrypt(nonce, block, aad)
        dst.write(struct.pack(">I", len(ct)))
        dst.write(nonce)
        dst.write(ct)
        idx += 1
        if final:
            break


def decrypt_stream(src: IO[bytes], key: bytes) -> Iterator[bytes]:
    aes = AESGCM(key)
    if src.read(len(MAGIC)) != MAGIC:
        raise ValueError("not an encrypted object")
    idx = 0
    hdr = src.read(4)
    while True:
        if len(hdr) != 4:
            raise ValueError("truncated ciphertext")
        (length,) = struct.unpack(">I", hdr)
        nonce = src.read(12)
        ct = src.read(length)
        if len(ct) != length:
            raise ValueError("truncated ciphertext")
        nxt = src.read(4)
        final = not nxt
        yield aes.decrypt(nonce, ct, struct.pack(">QB", idx, 1 if final else 0))
        if final:
            return
        hdr = nxt
        idx += 1


def encrypt_bytes(data: bytes, key: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, None)


def decrypt_bytes(blob: bytes, key: bytes) -> bytes:
    return AESGCM(key).decrypt(blob[:12], blob[12:], None)


def encrypt_secret(value: str) -> str:
    """Encrypt small secrets (OAuth tokens, webhook URLs) for DB storage."""
    return base64.b64encode(encrypt_bytes(value.encode(), derive_key("secrets"))).decode()


def decrypt_secret(value: str) -> str:
    return decrypt_bytes(base64.b64decode(value), derive_key("secrets")).decode()


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hmac.new(derive_key("token-hash"), token.encode(), hashlib.sha256).hexdigest()


def sign_payload(payload: dict[str, Any], ttl_s: int) -> str:
    body = dict(payload)
    body["exp"] = int(time.time()) + ttl_s
    raw = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode()).rstrip(b"=")
    sig = hmac.new(derive_key("signing"), raw, hashlib.sha256).digest()
    return raw.decode() + "." + base64.urlsafe_b64encode(sig).rstrip(b"=").decode()


def verify_payload(token: str) -> dict[str, Any] | None:
    try:
        raw, sig = token.split(".", 1)
        expected = base64.urlsafe_b64encode(
            hmac.new(derive_key("signing"), raw.encode(), hashlib.sha256).digest()
        ).rstrip(b"=").decode()
        if not hmac.compare_digest(expected, sig):
            return None
        pad = "=" * (-len(raw) % 4)
        body = json.loads(base64.urlsafe_b64decode(raw + pad))
        if int(body.get("exp", 0)) < time.time():
            return None
        return body
    except Exception:  # noqa: BLE001
        return None


def sha256_file(fp: IO[bytes]) -> str:
    h = hashlib.sha256()
    fp.seek(0)
    for block in iter(lambda: fp.read(CHUNK), b""):
        h.update(block)
    fp.seek(0)
    return h.hexdigest()
