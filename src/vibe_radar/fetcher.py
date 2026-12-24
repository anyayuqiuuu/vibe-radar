"""合规公开数据源抓取与多格式解析：RSS/Atom、Discourse、V2EX、HN、GitHub Issues、StackExchange。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
import gzip
import html
import http.client
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
from typing import Any, Callable, Sequence
import urllib.error
from urllib.parse import urlparse, urlunparse
import urllib.request
import xml.etree.ElementTree as ET

from vibe_radar.config import SourceConfig, validate_source, validate_sources
from vibe_radar.privacy import redact_text

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_503_MAX_RETRIES = 2
DEFAULT_503_BACKOFF_SECONDS = 0.5
DEFAULT_FETCH_WORKERS = 4

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DISCOURSE_ENGAGEMENT_ZH_RE = re.compile(r"(\d+)\s*个帖子\s*[-–—]\s*(\d+)\s*位参与者")
_DISCOURSE_ENGAGEMENT_EN_RE = re.compile(
    r"(\d+)\s+posts?\s*[-–—]\s*(\d+)\s+participants?", re.IGNORECASE
)
_GH_TOKEN_LOCK = threading.Lock()
_GH_TOKEN_STATE: dict[str, object] = {"loaded": False, "token": None}

HttpFetcher = Callable[[str, float], bytes]


@dataclass(frozen=True)
class FetchItem:
    source: str
    title: str
    url: str
    summary: str = ""
    published_at: str | None = None
    engagement: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FetchResult:
    run_date: str
    items: list[FetchItem] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.run_date,
            "count": len(self.items),
            "errors": list(self.errors),
            "items": [item.to_dict() for item in self.items],
        }


def resolve_github_token() -> str | None:
    """优先读 GITHUB_TOKEN/GH_TOKEN，否则复用本机已登录 gh CLI 令牌（进程内线程安全缓存一次）。"""
    env_token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if env_token:
        return env_token
    if _GH_TOKEN_STATE["loaded"]:
        cached = _GH_TOKEN_STATE["token"]
        return cached if isinstance(cached, str) and cached else None
    with _GH_TOKEN_LOCK:
        if _GH_TOKEN_STATE["loaded"]:
            cached = _GH_TOKEN_STATE["token"]
            return cached if isinstance(cached, str) and cached else None
        token = ""
        gh_bin = shutil.which("gh")
        if gh_bin:
            try:
                res = subprocess.run(
                    [gh_bin, "auth", "token"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5.0,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                token = (res.stdout or "").strip() if res.returncode == 0 else ""
            except Exception:  # noqa: BLE001
                token = ""
        _GH_TOKEN_STATE["token"] = token or None
        _GH_TOKEN_STATE["loaded"] = True
        return token or None


def _default_http_fetch(url: str, timeout: float) -> bytes:
    parsed = urlparse(url)
    headers = {
        "User-Agent": "vibe-radar/0.2",
        "Accept": "application/json, application/xml, text/xml, */*",
    }
    if parsed.hostname and parsed.hostname.lower() == "api.github.com":
        headers["Accept"] = "application/vnd.github+json"
        token = resolve_github_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        encoding = str(resp.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or raw[:2] == b"\x1f\x8b":
            return gzip.decompress(raw)
        return raw


def _normalize_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    return urlunparse((scheme, netloc, path, parsed.params, parsed.query, ""))


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _child_text(elem: ET.Element, names: tuple[str, ...]) -> str:
    for child in elem:
        if _local_tag(child.tag) in names and child.text:
            return child.text.strip()
    return ""


def _clean_html_summary(raw: str, max_len: int) -> str:
    """先去 HTML 标签并反转义实体，再按字符截断，避免把 <a href=...> 截成半截标签。"""
    if not raw:
        return ""
    return " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw)).split())[:max_len]


def _extract_rss_engagement(summary: str) -> int:
    """从 Discourse RSS 摘要末尾提取回复与参与人数作为互动热度。"""
    if not summary:
        return 0
    for pattern in (_DISCOURSE_ENGAGEMENT_ZH_RE, _DISCOURSE_ENGAGEMENT_EN_RE):
        match = pattern.search(summary)
        if match:
            posts = int(match.group(1))
            participants = int(match.group(2))
            return max(0, posts - 1) + max(0, participants - 1)
    return 0


def _parse_rss_or_atom(src: SourceConfig, payload: bytes) -> list[FetchItem]:
    root = ET.fromstring(payload)
    items: list[FetchItem] = []

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag == "item":
            title = _child_text(elem, ("title",))
            link = _child_text(elem, ("link",))
            raw_summary = _child_text(elem, ("description", "summary"))
            published = _child_text(elem, ("pubDate", "published", "updated")) or None
            if title and link:
                items.append(
                    FetchItem(
                        source=src.name,
                        title=title,
                        url=link,
                        summary=_clean_html_summary(raw_summary, 800),
                        published_at=published,
                        engagement=_extract_rss_engagement(raw_summary),
                    )
                )
        elif tag == "entry":
            title = _child_text(elem, ("title",))
            link = ""
            for child in elem:
                if _local_tag(child.tag) == "link":
                    href = child.attrib.get("href", "").strip()
                    if href:
                        link = href
                        break
            raw_summary = _child_text(elem, ("summary", "content"))
            published = _child_text(elem, ("updated", "published")) or None
            if title and link:
                items.append(
                    FetchItem(
                        source=src.name,
                        title=title,
                        url=link,
                        summary=_clean_html_summary(raw_summary, 800),
                        published_at=published,
                        engagement=_extract_rss_engagement(raw_summary),
                    )
                )
    return items


def _parse_discourse(src: SourceConfig, payload: bytes) -> list[FetchItem]:
    """同时支持 Discourse 分类 RSS/Atom（.rss）与 JSON（.json）。"""
    stripped = payload.lstrip()
    if stripped.startswith(b"{"):
        data = json.loads(payload.decode("utf-8"))
        topic_list = data.get("topic_list") if isinstance(data, dict) else {}
        topics = topic_list.get("topics") if isinstance(topic_list, dict) else []
        parsed_base = urlparse(src.url)
        origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
        items: list[FetchItem] = []
        for topic in topics if isinstance(topics, list) else []:
            if not isinstance(topic, dict):
                continue
            title = str(topic.get("title") or "").strip()
            topic_id = topic.get("id")
            slug = str(topic.get("slug") or "").strip()
            if not (title and topic_id):
                continue
            url = f"{origin}/t/{slug}/{topic_id}" if slug else f"{origin}/t/{topic_id}"
            summary = _clean_html_summary(str(topic.get("excerpt") or ""), 500)
            published = topic.get("bumped_at") or topic.get("created_at")
            replies = max(
                0,
                int(
                    topic.get("reply_count")
                    if topic.get("reply_count") is not None
                    else max(0, int(topic.get("posts_count") or 1) - 1)
                ),
            )
            likes = max(0, int(topic.get("like_count") or 0))
            items.append(
                FetchItem(
                    source=src.name,
                    title=title,
                    url=url,
                    summary=summary,
                    published_at=str(published) if published else None,
                    engagement=replies + likes,
                )
            )
        return items
    return _parse_rss_or_atom(src, payload)


def _parse_github_issues(src: SourceConfig, payload: bytes) -> list[FetchItem]:
    data = json.loads(payload.decode("utf-8"))
    items: list[FetchItem] = []
    for issue in data.get("items", []):
        if not isinstance(issue, dict):
            continue
        url = str(issue.get("html_url") or "").strip()
        title = str(issue.get("title") or "").strip()
        if not (title and url):
            continue
        items.append(
            FetchItem(
                source=src.name,
                title=title,
                url=url,
                summary=str(issue.get("body") or "").strip()[:500],
                published_at=issue.get("updated_at"),
                engagement=max(0, int(issue.get("comments") or 0)),
            )
        )
    return items


def _parse_hacker_news(src: SourceConfig, payload: bytes) -> list[FetchItem]:
    data = json.loads(payload.decode("utf-8"))
    items: list[FetchItem] = []
    for hit in data.get("hits", []):
        if not isinstance(hit, dict):
            continue
        title = str(hit.get("title") or "").strip()
        obj_id = str(hit.get("objectID") or "").strip()
        url = str(hit.get("url") or "").strip()
        if not url and obj_id:
            url = f"https://news.ycombinator.com/item?id={obj_id}"
        raw_summary = str(hit.get("story_text") or hit.get("comment_text") or "")
        summary = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw_summary)).split())[:500]
        points = max(0, int(hit.get("points") or 0))
        comments = max(0, int(hit.get("num_comments") or 0))
        if title and url:
            items.append(
                FetchItem(
                    source=src.name,
                    title=title,
                    url=url,
                    summary=summary,
                    published_at=hit.get("created_at"),
                    engagement=points + comments * 2,
                )
            )
    return items


def _parse_v2ex(src: SourceConfig, payload: bytes) -> list[FetchItem]:
    data = json.loads(payload.decode("utf-8"))
    items: list[FetchItem] = []
    if not isinstance(data, list):
        return items
    for topic in data:
        if not isinstance(topic, dict):
            continue
        title = str(topic.get("title") or "").strip()
        url = str(topic.get("url") or "").strip()
        content = str(topic.get("content") or "").strip()
        created = topic.get("created")
        published = (
            datetime.fromtimestamp(created, tz=timezone.utc).isoformat()
            if isinstance(created, (int, float))
            else None
        )
        replies = max(0, int(topic.get("replies") or 0))
        if title and url:
            items.append(
                FetchItem(
                    source=src.name,
                    title=title,
                    url=url,
                    summary=content[:500],
                    published_at=published,
                    engagement=replies,
                )
            )
    return items


def _parse_stackexchange(src: SourceConfig, payload: bytes) -> list[FetchItem]:
    raw_bytes = gzip.decompress(payload) if payload[:2] == b"\x1f\x8b" else payload
    data = json.loads(raw_bytes.decode("utf-8"))
    items: list[FetchItem] = []
    for q in data.get("items", []):
        if not isinstance(q, dict):
            continue
        title = html.unescape(str(q.get("title") or "").strip())
        url = str(q.get("link") or "").strip()
        raw_body = str(q.get("body") or "")
        body_text = " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw_body)).split())
        created = q.get("last_activity_date") or q.get("creation_date")
        published = (
            datetime.fromtimestamp(created, tz=timezone.utc).isoformat()
            if isinstance(created, (int, float))
            else None
        )
        score = max(0, int(q.get("score") or 0))
        answers = max(0, int(q.get("answer_count") or 0))
        if title and url:
            items.append(
                FetchItem(
                    source=src.name,
                    title=title,
                    url=url,
                    summary=body_text[:500],
                    published_at=published,
                    engagement=score + answers * 2,
                )
            )
    return items


_PARSERS: dict[str, Callable[[SourceConfig, bytes], list[FetchItem]]] = {
    "rss": _parse_rss_or_atom,
    "discourse": _parse_discourse,
    "github_issues": _parse_github_issues,
    "hacker_news": _parse_hacker_news,
    "v2ex": _parse_v2ex,
    "stackexchange": _parse_stackexchange,
}


def _dedupe_items(items: Sequence[FetchItem]) -> list[FetchItem]:
    seen: set[str] = set()
    unique: list[FetchItem] = []
    for item in items:
        key = _normalize_url(item.url)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _redact_item(item: FetchItem) -> FetchItem:
    return FetchItem(
        source=item.source,
        title=redact_text(item.title),
        url=item.url,
        summary=redact_text(item.summary),
        published_at=item.published_at,
        engagement=item.engagement,
    )


_TRANSIENT_HTTP_STATUSES = frozenset({502, 503, 504})


def _is_http_503(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 503:
        return True
    return getattr(exc, "code", None) == 503


def _is_transient_transport_error(exc: Exception) -> bool:
    """识别瞬时代理 502/503/504、TLS EOF 或连接被重置等可重试网络抖动（不含普通超时与 4xx）。"""
    if isinstance(exc, urllib.error.HTTPError) and exc.code in _TRANSIENT_HTTP_STATUSES:
        return True
    if getattr(exc, "code", None) in _TRANSIENT_HTTP_STATUSES:
        return True
    if isinstance(exc, (ssl.SSLError, ConnectionResetError, http.client.RemoteDisconnected)):
        return True
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        reason = exc.reason
        if isinstance(reason, (ssl.SSLError, ConnectionResetError, http.client.RemoteDisconnected)):
            return True
        msg = str(reason).lower()
        if any(tok in msg for tok in ("unexpected_eof_while_reading", "connection reset", "remote end closed")):
            return True
    return False


def _fetch_with_503_retry(
    src: SourceConfig,
    *,
    fetcher: HttpFetcher,
    timeout: float,
    max_503_retries: int,
    retry_backoff_seconds: float,
    sleep_fn: Callable[[float], None],
) -> tuple[bytes, int]:
    attempts = 0
    while True:
        attempts += 1
        try:
            return fetcher(src.url, timeout), attempts
        except Exception as exc:  # noqa: BLE001
            if _is_transient_transport_error(exc) and attempts <= max_503_retries:
                if retry_backoff_seconds > 0:
                    sleep_fn(retry_backoff_seconds * attempts)
                continue
            raise


def fetch_source(
    source: SourceConfig,
    *,
    fetcher: HttpFetcher = _default_http_fetch,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_503_retries: int = DEFAULT_503_MAX_RETRIES,
    retry_backoff_seconds: float = DEFAULT_503_BACKOFF_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[FetchItem]:
    """校验、拉取、解析、脱敏并去重单个数据源。"""
    if max_503_retries < 0:
        raise ValueError("max_503_retries must be non-negative")
    validate_source(source)
    payload, _ = _fetch_with_503_retry(
        source,
        fetcher=fetcher,
        timeout=timeout,
        max_503_retries=max_503_retries,
        retry_backoff_seconds=retry_backoff_seconds,
        sleep_fn=sleep_fn,
    )
    parsed = _PARSERS[source.parser](source, payload)
    return _dedupe_items([_redact_item(it) for it in parsed])


def fetch_all_sources(
    sources: Sequence[SourceConfig],
    *,
    today: date | str | None = None,
    fetcher: HttpFetcher = _default_http_fetch,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_503_retries: int = DEFAULT_503_MAX_RETRIES,
    retry_backoff_seconds: float = DEFAULT_503_BACKOFF_SECONDS,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_workers: int = DEFAULT_FETCH_WORKERS,
) -> FetchResult:
    """并发拉取全部已启用合规数据源，单源异常隔离，保序输出去重脱敏结果。"""
    if max_503_retries < 0:
        raise ValueError("max_503_retries must be non-negative")
    enabled_sources = [s for s in sources if s.enabled]
    validated = validate_sources(enabled_sources)

    if isinstance(today, date):
        day_str = today.isoformat()
    elif isinstance(today, str) and today.strip():
        day_str = today.strip()
    else:
        day_str = date.today().isoformat()

    def _fetch_one(
        src: SourceConfig,
    ) -> tuple[list[FetchItem] | None, dict[str, str] | None]:
        try:
            items = fetch_source(
                src,
                fetcher=fetcher,
                timeout=timeout,
                max_503_retries=max_503_retries,
                retry_backoff_seconds=retry_backoff_seconds,
                sleep_fn=sleep_fn,
            )
            return items, None
        except Exception as exc:  # noqa: BLE001
            err_msg = f"{type(exc).__name__}: {exc}"
            if _is_http_503(exc):
                attempts = max_503_retries + 1
                logger.warning(
                    "Source %s (%s) degraded after %d attempts on HTTP 503: %s",
                    src.name,
                    src.url,
                    attempts,
                    err_msg,
                )
                return (
                    None,
                    {
                        "source": src.name,
                        "url": src.url,
                        "error": err_msg,
                        "status": "degraded",
                        "reason": "http_503_service_unavailable",
                        "attempts": str(attempts),
                    },
                )
            logger.warning("Failed to fetch source %s (%s): %s", src.name, src.url, err_msg)
            return None, {"source": src.name, "url": src.url, "error": err_msg}

    if len(validated) > 1 and max_workers > 1:
        worker_count = min(max_workers, len(validated))
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            per_source_results = list(pool.map(_fetch_one, validated))
    else:
        per_source_results = [_fetch_one(src) for src in validated]

    raw_items: list[FetchItem] = []
    errors: list[dict[str, str]] = []
    for items, err in per_source_results:
        if err is not None:
            errors.append(err)
        elif items:
            raw_items.extend(items)

    return FetchResult(
        run_date=day_str,
        items=_dedupe_items(raw_items),
        errors=errors,
    )
