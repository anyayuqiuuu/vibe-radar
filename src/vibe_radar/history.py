"""14 天跨天去重与推荐历史持久化（同时支持 topic_key、source_urls 与历史标题避重）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any, Sequence

from vibe_radar.privacy import redact_text

DEFAULT_DEDUPE_DAYS = 14
DEFAULT_RETENTION_DAYS = 30


@dataclass(frozen=True)
class RecentHistoryBundle:
    topic_scores: dict[str, int]
    seen_source_urls: frozenset[str]
    recent_titles: tuple[str, ...]
    entries: tuple[dict[str, Any], ...]


def normalize_source_url(raw_url: str) -> str:
    return raw_url.strip().rstrip("/").casefold()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def _load_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def load_recent_history_bundle(
    history_path: Path,
    run_day: date,
    window_days: int = DEFAULT_DEDUPE_DAYS,
    *,
    include_today: bool = False,
) -> RecentHistoryBundle:
    """加载最近 window_days 天内的推荐历史（含 topic_key、原帖 URL 与标题，最新优先）。"""
    if window_days <= 0:
        return RecentHistoryBundle(
            topic_scores={},
            seen_source_urls=frozenset(),
            recent_titles=(),
            entries=(),
        )
    data = _load_json_dict(history_path)
    if not data or not isinstance(data.get("entries"), list):
        return RecentHistoryBundle(
            topic_scores={},
            seen_source_urls=frozenset(),
            recent_titles=(),
            entries=(),
        )

    cutoff = run_day - timedelta(days=window_days)
    recent: dict[str, int] = {}
    seen_urls: set[str] = set()
    in_window: list[tuple[date, int, dict[str, Any]]] = []

    for idx, entry in enumerate(data["entries"]):
        if not isinstance(entry, dict):
            continue
        entry_date_raw = str(entry.get("work_date") or "").strip()
        if not entry_date_raw:
            continue
        try:
            entry_day = date.fromisoformat(entry_date_raw[:10])
        except ValueError:
            continue
        in_range = (
            cutoff <= entry_day <= run_day
            if include_today
            else cutoff <= entry_day < run_day
        )
        if not in_range:
            continue
        in_window.append((entry_day, idx, entry))

        topic_key = str(entry.get("topic_key") or "").strip()
        if topic_key:
            score = int(entry.get("score") or 0)
            if topic_key not in recent or score > recent[topic_key]:
                recent[topic_key] = score

        raw_urls = entry.get("source_urls")
        if isinstance(raw_urls, list):
            for u in raw_urls:
                norm = normalize_source_url(str(u or ""))
                if norm:
                    seen_urls.add(norm)

    in_window.sort(key=lambda item: (item[0], item[1]), reverse=True)
    titles: list[str] = []
    seen_titles: set[str] = set()
    ordered_entries: list[dict[str, Any]] = []
    for _entry_day, _idx, entry in in_window:
        ordered_entries.append(dict(entry))
        raw_backups = entry.get("backup_titles")
        backup_list = raw_backups if isinstance(raw_backups, list) else []
        for raw_t in (entry.get("title"), *backup_list):
            t = str(raw_t or "").strip()
            if t and t.casefold() not in seen_titles:
                seen_titles.add(t.casefold())
                titles.append(t)

    return RecentHistoryBundle(
        topic_scores=recent,
        seen_source_urls=frozenset(seen_urls),
        recent_titles=tuple(titles[:20]),
        entries=tuple(ordered_entries),
    )


def record_history_entry(
    history_path: Path,
    *,
    run_day: date,
    work_date: str,
    topic_key: str,
    title: str,
    source_urls: Sequence[str] = (),
    backup_titles: Sequence[str] = (),
    score: int = 15,
    mentions: int = 1,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    replace_same_day: bool = True,
    source: str = "radar",
) -> dict[str, Any]:
    """原子写入一条推荐历史并自动清理过期记录。"""
    clean_topic = str(topic_key or "").strip()
    clean_title = redact_text(str(title or "").strip())
    if not clean_topic or not clean_title:
        raise ValueError("topic_key and title must be non-empty")

    data = _load_json_dict(history_path) or {}
    existing = data.get("entries") if isinstance(data.get("entries"), list) else []
    cutoff = run_day - timedelta(days=max(1, retention_days))

    kept: list[dict[str, Any]] = []
    for entry in existing:
        if not isinstance(entry, dict):
            continue
        entry_date_raw = str(entry.get("work_date") or "").strip()
        entry_topic = str(entry.get("topic_key") or "").strip()
        if entry_date_raw == work_date:
            if replace_same_day or entry_topic == clean_topic:
                continue
        try:
            if date.fromisoformat(entry_date_raw[:10]) >= cutoff:
                kept.append(entry)
        except ValueError:
            continue

    deduped_urls: list[str] = []
    seen_u: set[str] = set()
    for raw_u in source_urls:
        u = str(raw_u or "").strip()
        norm = normalize_source_url(u)
        if norm and norm not in seen_u:
            seen_u.add(norm)
            deduped_urls.append(u)

    clean_backups = [
        redact_text(str(t or "").strip())
        for t in backup_titles
        if str(t or "").strip()
    ]

    record = {
        "work_date": work_date,
        "topic_key": clean_topic,
        "title": clean_title,
        "score": int(score),
        "mentions": max(1, int(mentions)),
        "source_urls": deduped_urls,
        "backup_titles": clean_backups,
        "recorded_by": source,
    }
    kept.append(record)
    _atomic_write_json(history_path, {"entries": kept})
    return record


def prune_history(
    history_path: Path,
    *,
    run_day: date,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> tuple[int, int]:
    """清理超过 retention_days 天的过期历史，返回 (保留条数, 清理条数)。"""
    data = _load_json_dict(history_path)
    if not data or not isinstance(data.get("entries"), list):
        return 0, 0
    cutoff = run_day - timedelta(days=max(1, retention_days))
    kept: list[dict[str, Any]] = []
    removed = 0
    for entry in data["entries"]:
        if not isinstance(entry, dict):
            removed += 1
            continue
        entry_date_raw = str(entry.get("work_date") or "").strip()
        try:
            if date.fromisoformat(entry_date_raw[:10]) >= cutoff:
                kept.append(entry)
            else:
                removed += 1
        except ValueError:
            removed += 1
    if removed > 0:
        _atomic_write_json(history_path, {"entries": kept})
    return len(kept), removed
