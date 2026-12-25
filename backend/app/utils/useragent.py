"""Minimal browser/OS summary from a User-Agent header (spec §34: "device/browser info حداقلی").

Only the browser family + major version and the OS family are kept - never the full UA string, never a device model.
"""
from __future__ import annotations

import re

_BROWSERS = (
    ("Edge", re.compile(r"\b(?:Edg|EdgA|EdgiOS)/(\d+)")),
    ("Opera", re.compile(r"\bOPR/(\d+)")),
    ("Firefox", re.compile(r"\b(?:Firefox|FxiOS)/(\d+)")),
    ("Chrome", re.compile(r"\b(?:Chrome|CriOS)/(\d+)")),
    ("Safari", re.compile(r"\bVersion/(\d+)[^ ]* (?:Mobile/\S+ )?Safari/")),
)
_OS = (
    ("Android", re.compile(r"Android (\d+)")),
    ("iOS", re.compile(r"(?:iPhone|iPad|iPod).*? OS (\d+)")),
    ("Windows", re.compile(r"Windows NT")),
    ("macOS", re.compile(r"Mac OS X")),
    ("Linux", re.compile(r"Linux")),
)


def summarize_user_agent(ua: str | None) -> str:
    if not ua:
        return "unknown"
    ua = ua[:400]
    browser = "unknown browser"
    for name, rx in _BROWSERS:
        m = rx.search(ua)
        if m:
            browser = f"{name} {m.group(1)}"
            break
    os_name = "unknown OS"
    for name, rx in _OS:
        m = rx.search(ua)
        if m:
            os_name = f"{name} {m.group(1)}" if m.groups() else name
            break
    return f"{browser} / {os_name}"
