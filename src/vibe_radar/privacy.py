"""基础隐私脱敏工具：抹除邮箱、手机号、本地绝对路径与 IPv4 地址。"""

from __future__ import annotations

import re

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"),
        "[REDACTED_PHONE]",
    ),
    (
        re.compile(
            r"[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n\s，。；！？、]+\\)*[^\\/:*?\"<>|\r\n\s，。；！？、]+"
        ),
        "[REDACTED_PATH]",
    ),
    (
        re.compile(
            r"(?<![A-Za-z0-9_])/(?:Users|home|root|var|etc|opt|tmp)/[^\s，。；！？、]+"
        ),
        "[REDACTED_PATH]",
    ),
    (
        re.compile(
            r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
        ),
        "[REDACTED_IP]",
    ),
)


def redact_text(text: str) -> str:
    """过滤文本中的常见个人隐私字段（邮箱、手机号、本地绝对路径、IPv4）。"""
    if not text:
        return ""
    result = text
    for pattern, replacement in _REDACTION_PATTERNS:
        result = pattern.sub(replacement, result)
    return result
