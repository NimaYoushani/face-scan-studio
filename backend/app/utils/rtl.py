"""Minimal Persian/Arabic text shaping + bidirectional reordering for PDF drawing (no third-party packages).

reportlab draws glyphs for code points one after another: it does neither joining (initial/medial/final forms) nor
right-to-left reordering. This module does both for the text this project prints:

  shape(text)   logical Persian text -> logical text where every letter is replaced by its contextual presentation
                form (derived from the Unicode character database, so no hand-made table can be wrong), lam-alef
                ligatures included. ZWNJ (half-space) breaks the join and is dropped from the output.
  visual(text)  reorders a (shaped) logical line into visual left-to-right order with a compact implementation of the
                Unicode Bidirectional Algorithm (rules W1-W7, N1-N2, I1-I2, L2, mirroring) - Latin words, numbers and
                units such as "130.7 mm" stay left-to-right inside right-to-left sentences.
  rtl_line(text) = visual(shape(text)); use it per LINE (wrap first, then call).

Limits (documented in docs/): no kerning, no mark positioning (diacritics are stripped), no explicit embeddings/isolates.
Fine for reports made of short labels, numbers and sentences; not a general text engine.
"""
from __future__ import annotations

import unicodedata
from typing import Optional

ZWNJ, ZWJ, TATWEEL = "‌", "‍", "ـ"
_FORMS: dict[str, dict[str, str]] = {}
_LAM_ALEF = {"آ": ("ﻵ", "ﻶ"), "أ": ("ﻷ", "ﻸ"),
             "إ": ("ﻹ", "ﻺ"), "ا": ("ﻻ", "ﻼ")}      # (isolated, final)
_NORMALIZE = str.maketrans({"ك": "ک", "ي": "ی", "ى": "ی", "ۀ": "ه", "ە": "ه"})
_MIRROR = {"(": ")", ")": "(", "[": "]", "]": "[", "{": "}", "}": "{", "<": ">", ">": "<", "«": "»", "»": "«"}


def _build_forms() -> None:
    for cp in list(range(0xFB50, 0xFDFF + 1)) + list(range(0xFE70, 0xFEFF + 1)):
        ch = chr(cp)
        dec = unicodedata.decomposition(ch)
        if not dec.startswith("<"):
            continue
        tag, _, rest = dec.partition(" ")
        tag = tag.strip("<>")
        parts = rest.split()
        if tag in ("isolated", "initial", "medial", "final") and len(parts) == 1:
            _FORMS.setdefault(chr(int(parts[0], 16)), {})[tag] = ch


_build_forms()


def _joins_next(ch: str) -> bool:
    return ch == TATWEEL or "initial" in _FORMS.get(ch, ())


def _joins_prev(ch: str) -> bool:
    return ch == TATWEEL or "final" in _FORMS.get(ch, ())


def _is_mark(ch: str) -> bool:
    return unicodedata.category(ch) == "Mn" and 0x0600 <= ord(ch) <= 0x06FF


def normalize(text: str) -> str:
    """Arabic yeh/kaf -> Persian forms (the project's font has no glyph for U+06C0) and strip harakat."""
    return "".join(c for c in text.translate(_NORMALIZE) if not _is_mark(c))


def shape(text: str) -> str:
    text = normalize(text)
    chars, out, i, n = list(text), [], 0, len(text)
    while i < n:
        ch = chars[i]
        if ch == ZWNJ or ch == ZWJ:
            i += 1
            continue
        if ch not in _FORMS and ch != TATWEEL:
            out.append(ch)
            i += 1
            continue
        prev = chars[i - 1] if i > 0 else ""
        nxt = chars[i + 1] if i + 1 < n else ""
        connect_prev = bool(prev) and _joins_next(prev) and _joins_prev(ch)
        if ch == "ل" and nxt in _LAM_ALEF:
            iso, fin = _LAM_ALEF[nxt]
            out.append(fin if connect_prev else iso)
            i += 2
            continue
        connect_next = bool(nxt) and _joins_next(ch) and _joins_prev(nxt)
        forms = _FORMS.get(ch, {})
        key = ("medial" if connect_next else "final") if connect_prev else ("initial" if connect_next else "isolated")
        out.append(forms.get(key) or forms.get("isolated") or ch)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------------------------- bidi
def contains_rtl(text: str) -> bool:
    return any(unicodedata.bidirectional(c) in ("R", "AL") for c in text)


def _resolve_levels(text: str, base_rtl: bool) -> list[int]:
    types = [unicodedata.bidirectional(c) for c in text]
    sot = "R" if base_rtl else "L"
    n = len(types)
    prev = sot
    for i, t in enumerate(types):                                   # W1
        if t == "NSM":
            types[i] = prev
        prev = types[i]
    last = sot
    for i, t in enumerate(types):                                   # W2
        if t in ("L", "R", "AL"):
            last = t
        elif t == "EN" and last == "AL":
            types[i] = "AN"
    types = ["R" if t == "AL" else t for t in types]                # W3
    for i in range(1, n - 1):                                       # W4
        if types[i] == "ES" and types[i - 1] == "EN" and types[i + 1] == "EN":
            types[i] = "EN"
        elif types[i] == "CS" and types[i - 1] == types[i + 1] and types[i - 1] in ("EN", "AN"):
            types[i] = types[i - 1]
    i = 0
    while i < n:                                                    # W5
        if types[i] == "ET":
            j = i
            while j < n and types[j] == "ET":
                j += 1
            if (i > 0 and types[i - 1] == "EN") or (j < n and types[j] == "EN"):
                for k in range(i, j):
                    types[k] = "EN"
            i = j
        else:
            i += 1
    types = ["ON" if t in ("ES", "ET", "CS") else t for t in types]  # W6
    last = sot
    for i, t in enumerate(types):                                   # W7
        if t in ("L", "R"):
            last = t
        elif t == "EN" and last == "L":
            types[i] = "L"

    def strong(t: str) -> Optional[str]:
        return "L" if t == "L" else "R" if t in ("R", "EN", "AN") else None

    neutral = {"B", "S", "WS", "ON", "BN", "LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
    emb = "R" if base_rtl else "L"
    i = 0
    while i < n:                                                    # N1 / N2
        if types[i] in neutral:
            j = i
            while j < n and types[j] in neutral:
                j += 1
            before = strong(types[i - 1]) if i > 0 else sot
            after = strong(types[j]) if j < n else sot
            res = before if before == after and before else emb
            for k in range(i, j):
                types[k] = res
            i = j
        else:
            i += 1
    e = 1 if base_rtl else 0
    levels = []
    for t in types:                                                 # I1 / I2
        if e % 2 == 0:
            levels.append(e if t == "L" else e + 1 if t == "R" else e + 2)
        else:
            levels.append(e if t == "R" else e + 1)
    return levels


def visual(text: str, base_rtl: Optional[bool] = None) -> str:
    """Logical (already shaped) single line -> visual left-to-right character order."""
    if not text:
        return text
    if base_rtl is None:
        base_rtl = contains_rtl(text)
    levels = _resolve_levels(text, base_rtl)
    n = len(text)
    order = list(range(n))
    odd = [lv for lv in levels if lv % 2 == 1]
    if odd:
        for lvl in range(max(levels), min(odd) - 1, -1):           # L2
            i = 0
            while i < n:
                if levels[order[i]] >= lvl:
                    j = i
                    while j < n and levels[order[j]] >= lvl:
                        j += 1
                    order[i:j] = reversed(order[i:j])
                    i = j
                else:
                    i += 1
    out = []
    for k in order:
        c = text[k]
        out.append(_MIRROR.get(c, c) if levels[k] % 2 == 1 else c)   # L4 (mirroring)
    return "".join(out)


def rtl_line(text: str, base_rtl: Optional[bool] = None) -> str:
    """Shape + reorder one line, ready for a glyph-by-code-point drawer (reportlab)."""
    return visual(shape(text), base_rtl)
