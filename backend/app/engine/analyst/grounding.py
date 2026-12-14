"""Numeric grounding for AI-written answers.

Every number in an answer must be explained by a value the platform computed (query results, calculator results)
or by the user's own question. A displayed number matches a computed value when the value rounds to it at the
precision shown, so "1.2M" matches 1,234,567, "12.5%" matches 0.1249 and "$1,234.56" matches 1234.561. Years and
small counts (≤ 10) are allowed. Anything else makes the answer ungrounded.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

SMALL_INT_MAX = 10
_SUFFIX = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9,
           "lakh": 1e5, "lakhs": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7}
# a number, optional decimals, optional magnitude suffix or percent sign; not part of a word/identifier
_NUM = re.compile(
    r"(?<![\w.])(-|−)?(\d{1,3}(?:,\d{2,3})+|\d+)(\.\d+)?\s?(%|(?:k|m|mn|b|bn|thousand|million|billion|lakhs?|crores?|cr)\b)?",
    re.I)
_DATE = re.compile(r"\b(19|20)\d{2}-\d{2}(-\d{2})?\b|\b\d{1,2}[/-]\d{1,2}[/-](19|20)?\d{2}\b")


class Token:
    __slots__ = ("text", "value", "tol", "percent", "is_int")

    def __init__(self, text: str, value: float, tol: float, percent: bool, is_int: bool):
        self.text, self.value, self.tol, self.percent, self.is_int = text, value, tol, percent, is_int


def number_tokens(text: str) -> list[Token]:
    text = _DATE.sub(" ", text)
    out = []
    for m in _NUM.finditer(text):
        sign, whole, frac, suf = m.group(1), m.group(2), m.group(3) or "", (m.group(4) or "").lower()
        digits = whole.replace(",", "") + frac
        try:
            v = float(digits)
        except ValueError:
            continue
        dec = len(frac) - 1 if frac else 0
        mult = 1.0
        pct = suf == "%"
        if suf and not pct:
            mult = _SUFFIX.get(suf, 1.0)
        tol = 0.5 * 10 ** (-dec) * mult
        v *= mult
        if sign:
            v = -v
        out.append(Token(m.group(0).strip(), v, tol, pct, not frac and not suf))
    return out


def collect_values(obj: Any, out: list[float] | None = None) -> list[float]:
    """All numbers inside a JSON-like structure, including numbers embedded in strings (labels, dates)."""
    out = [] if out is None else out
    if isinstance(obj, bool) or obj is None:
        return out
    if isinstance(obj, (int, float)):
        if math.isfinite(obj):
            out.append(float(obj))
    elif isinstance(obj, str):
        for t in number_tokens(obj):
            out.append(t.value)
        for y in re.findall(r"\b(?:19|20)\d{2}\b", obj):
            out.append(float(y))
    elif isinstance(obj, dict):
        for v in obj.values():
            collect_values(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            collect_values(v, out)
    return out


def _matches(t: Token, v: float) -> bool:
    candidates = [v]
    if t.percent:
        candidates = [v * 100, v]  # a ratio 0.125 shown as 12.5%, or a stored percentage 12.5
    for c in candidates:
        if abs(abs(c) - abs(t.value)) <= t.tol * 1.0000001:
            if t.value < 0 and c > 0 and not t.percent:
                continue
            return True
    return False


def ungrounded_numbers(answer: str, sources: Iterable[float], question: str = "") -> list[str]:
    values = list(sources) + [t.value for t in number_tokens(question)]
    bad = []
    for t in number_tokens(answer):
        if t.is_int and not t.percent and (abs(t.value) <= SMALL_INT_MAX or 1900 <= t.value <= 2100):
            continue
        if not any(_matches(t, v) for v in values):
            bad.append(t.text)
    return bad
