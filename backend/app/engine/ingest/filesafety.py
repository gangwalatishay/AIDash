"""Pre-parse file safety: type sniffing, zip-bomb/XXE guards, macro stripping, malware scanning.

Every uploaded spreadsheet is treated as untrusted input."""

from __future__ import annotations

import os
import socket
import struct
import tempfile
import zipfile
from dataclasses import dataclass, field

from app.config import get_settings


class UnsafeFileError(Exception):
    """The file is rejected; the message is safe to show to the user."""


OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
ZIP_MAGIC = b"PK\x03\x04"

MACRO_PARTS = ("xl/vbaProject.bin", "xl/vbaProjectSignature.bin", "xl/activeX/", "xl/macrosheets/",
               "xl/embeddings/", "customUI/", "xl/dialogsheets/")


@dataclass
class SafetyReport:
    kind: str
    removed_parts: list[str] = field(default_factory=list)
    uncompressed_bytes: int = 0
    notes: list[str] = field(default_factory=list)


def detect_kind(path: str, filename: str) -> str:
    """Determine the real file kind from content (never trust the extension alone)."""
    ext = os.path.splitext(filename.lower())[1]
    with open(path, "rb") as fh:
        head = fh.read(8)
    if head.startswith(ZIP_MAGIC):
        if ext in (".xlsx", ".xlsm", ".xltx", ".xltm", ""):
            return "xlsx"
        if ext == ".csv":
            raise UnsafeFileError("The file has a .csv extension but is a ZIP archive.")
        return "xlsx"
    if head.startswith(OLE_MAGIC):
        if ext in (".xls", ".xlt", ""):
            return "xls"
        if ext in (".xlsx", ".xlsm"):
            # Password-protected/encrypted OOXML files are stored in an OLE container
            raise UnsafeFileError(
                "This workbook is password-protected or encrypted. Remove the password in Excel "
                "(File > Info > Protect Workbook) and upload it again."
            )
        return "xls"
    if ext in (".csv", ".txt", ".tsv"):
        _check_text(path)
        return "csv"
    if ext in (".xlsx", ".xls"):
        raise UnsafeFileError("The file is corrupted or is not a valid Excel workbook. Re-export it from Excel.")
    raise UnsafeFileError("Unsupported file type. Upload .xlsx, .xls or .csv files.")


def _check_text(path: str) -> None:
    with open(path, "rb") as fh:
        sample = fh.read(65536)
    if not sample.strip():
        raise UnsafeFileError("The file is empty.")
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return  # UTF-16 with BOM
    if b"\x00" in sample:
        raise UnsafeFileError("The CSV file contains binary data and cannot be parsed.")


def check_and_sanitize_xlsx(path: str) -> SafetyReport:
    """Validate an OOXML archive against zip bombs / XXE vectors and strip macro & embedded
    executable content. Rewrites the archive in place if anything was removed."""
    s = get_settings()
    report = SafetyReport(kind="xlsx")
    compressed = os.path.getsize(path)
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise UnsafeFileError("The workbook is corrupted (invalid ZIP structure). Re-export it from Excel.") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > s.max_zip_entries:
            raise UnsafeFileError("The workbook contains too many internal parts.")
        total = 0
        for info in infos:
            name = info.filename
            if name.startswith("/") or ".." in name.split("/"):
                raise UnsafeFileError("The workbook contains unsafe internal paths.")
            if info.flag_bits & 0x1:
                raise UnsafeFileError("The workbook is encrypted. Remove the password and upload again.")
            total += info.file_size
            if info.compress_size and info.file_size / max(info.compress_size, 1) > s.max_zip_ratio and \
                    info.file_size > 10 * 1024 * 1024:
                raise UnsafeFileError("The workbook has a suspicious compression ratio (possible zip bomb).")
        report.uncompressed_bytes = total
        if total > s.max_zip_uncompressed_mb * 1024 * 1024:
            raise UnsafeFileError("The workbook expands to more data than allowed.")
        if total / max(compressed, 1) > s.max_zip_ratio * 2 and total > 50 * 1024 * 1024:
            raise UnsafeFileError("The workbook has a suspicious compression ratio (possible zip bomb).")
        names = {i.filename for i in infos}
        if "[Content_Types].xml" not in names:
            raise UnsafeFileError("The file is not a valid Excel workbook.")
        # XXE: reject DOCTYPE declarations in XML parts (Excel never writes them)
        for info in infos:
            if info.filename.endswith((".xml", ".rels")) and info.file_size < 64 * 1024 * 1024:
                with zf.open(info) as part:
                    head = part.read(4096)
                if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
                    raise UnsafeFileError("The workbook contains disallowed XML constructs (DTD/entities).")
        removed = [n for n in names if n.startswith(MACRO_PARTS)]
        if removed:
            _rewrite_without(zf, path, set(removed))
            report.removed_parts = sorted(removed)
            report.notes.append("Macros / embedded executable content were removed before processing.")
    return report


def _rewrite_without(zf: zipfile.ZipFile, path: str, remove: set[str]) -> None:
    fd, tmp = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
        for info in zf.infolist():
            if info.filename in remove:
                continue
            data = zf.read(info.filename)
            if info.filename == "[Content_Types].xml":
                data = data.replace(b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
                                    b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")
            if info.filename.endswith(".rels"):
                data = _strip_rels(data, remove)
            out.writestr(info, data)
    os.replace(tmp, path)


def _strip_rels(data: bytes, removed: set[str]) -> bytes:
    import re

    def keep(m: re.Match[bytes]) -> bytes:
        target = m.group(0)
        for r in removed:
            base = r.split("/")[-1].encode()
            if base and base in target:
                return b""
        return target

    return re.sub(rb"<Relationship [^>]*/>", keep, data)


def check_xls(path: str) -> SafetyReport:
    report = SafetyReport(kind="xls")
    with open(path, "rb") as fh:
        data = fh.read()
    if b"E\x00n\x00c\x00r\x00y\x00p\x00t\x00i\x00o\x00n\x00I\x00n\x00f\x00o" in data:
        raise UnsafeFileError("This workbook is password-protected. Remove the password and upload again.")
    if b"_\x00V\x00B\x00A\x00_\x00P\x00R\x00O\x00J\x00E\x00C\x00T" in data:
        report.notes.append("The legacy workbook contains a VBA project; macros are never executed and are ignored.")
    return report


# ---------------------------------------------------------------- malware scanning


def scan_for_malware(path: str) -> str:
    """Scan with ClamAV (clamd INSTREAM). Returns 'clean' or 'skipped'; raises on infection.
    If MALWARE_SCAN_REQUIRED is set, an unavailable scanner fails closed."""
    s = get_settings()
    if not s.clamav_host:
        if s.malware_scan_required:
            raise UnsafeFileError("Malware scanning is required but no scanner is configured.")
        return "skipped"
    try:
        with socket.create_connection((s.clamav_host, s.clamav_port), timeout=30) as sock:
            sock.sendall(b"zINSTREAM\0")
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(64 * 1024), b""):
                    sock.sendall(struct.pack(">I", len(chunk)) + chunk)
            sock.sendall(struct.pack(">I", 0))
            resp = b""
            while not resp.endswith(b"\0"):
                part = sock.recv(4096)
                if not part:
                    break
                resp += part
    except OSError as e:
        if s.malware_scan_required:
            raise UnsafeFileError("The malware scanner is unavailable; please retry shortly.") from e
        return "skipped"
    text = resp.decode(errors="replace").strip("\0").strip()
    if text.endswith("OK"):
        return "clean"
    if "FOUND" in text:
        raise UnsafeFileError("The file was flagged by the malware scanner and was rejected.")
    if s.malware_scan_required:
        raise UnsafeFileError("The malware scanner returned an error; please retry.")
    return "skipped"
