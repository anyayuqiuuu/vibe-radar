"""配置管理、合规域名校验与轻量 .env 加载器（零第三方依赖）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
from typing import Any, Literal, MutableMapping, Sequence
from urllib.parse import urlparse

ParserKind = Literal[
    "rss",
    "discourse",
    "v2ex",
    "hacker_news",
    "github_issues",
    "stackexchange",
]
SUPPORTED_PARSERS: tuple[str, ...] = (
    "rss",
    "discourse",
    "v2ex",
    "hacker_news",
    "github_issues",
    "stackexchange",
)

# 合规硬红线：禁止接入禁止商用或非官方采集平台
DISALLOWED_DOMAINS: tuple[str, ...] = (
    "reddit.com",
    "redd.it",
    "producthunt.com",
    "xiaohongshu.com",
    "xhslink.com",
    "zhihu.com",
    "mp.weixin.qq.com",
    "weixin.qq.com",
    "wx.qq.com",
)


@dataclass(frozen=True)
class SourceConfig:
    name: str
    url: str
    parser: str = "rss"
    ask_only: bool = False
    enabled: bool = True
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GitHubGateConfig:
    min_stars: int = 300
    active_stars: int = 100
    active_days: int = 365
    cache_ttl_days: int = 7
    prefer_gh_cli: bool = True
    search_limit: int = 25
    min_repo_size_kb: int = 5
    max_blocking_repos: int = 12
    per_query_blocking_quota: int = 4

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FilterConfig:
    blocked_keywords: tuple[str, ...] = ()
    extra_ask_sources: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "blocked_keywords": list(self.blocked_keywords),
            "extra_ask_sources": list(self.extra_ask_sources),
        }


@dataclass(frozen=True)
class RadarSettings:
    dedupe_days: int = 14
    history_retention_days: int = 30
    max_backups: int = 2

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RadarConfig:
    sources: tuple[SourceConfig, ...] = field(default_factory=tuple)
    github_gate: GitHubGateConfig = field(default_factory=GitHubGateConfig)
    filters: FilterConfig = field(default_factory=FilterConfig)
    radar: RadarSettings = field(default_factory=RadarSettings)

    def ask_only_source_names(self) -> frozenset[str]:
        names = {s.name.strip().lower() for s in self.sources if s.ask_only and s.name.strip()}
        names.update(s.strip().lower() for s in self.filters.extra_ask_sources if s.strip())
        return frozenset(names)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sources": [s.to_dict() for s in self.sources],
            "github_gate": self.github_gate.to_dict(),
            "filters": self.filters.to_dict(),
            "radar": self.radar.to_dict(),
        }


DEFAULT_SOURCES: tuple[SourceConfig, ...] = (
    SourceConfig(
        name="v2ex_qna",
        parser="v2ex",
        url="https://www.v2ex.com/api/topics/show.json?node_name=qna",
        ask_only=True,
        enabled=True,
        note="V2EX 问与答节点（官方公开 JSON 接口）",
    ),
    SourceConfig(
        name="v2ex_ideas",
        parser="v2ex",
        url="https://www.v2ex.com/api/topics/show.json?node_name=ideas",
        ask_only=False,
        enabled=True,
        note="V2EX 奇思妙想节点",
    ),
    SourceConfig(
        name="v2ex_latest",
        parser="v2ex",
        url="https://www.v2ex.com/api/topics/latest.json",
        ask_only=False,
        enabled=True,
        note="V2EX 最新主题",
    ),
    SourceConfig(
        name="appinn_ask_rss",
        parser="rss",
        url="https://meta.appinn.net/c/ask/7.rss",
        ask_only=True,
        enabled=True,
        note="小众软件问题求助区（Discourse 分类 ID=7）",
    ),
    SourceConfig(
        name="obsidian_zh_ask",
        parser="rss",
        url="https://forum-zh.obsidian.md/c/6.rss",
        ask_only=True,
        enabled=True,
        note="Obsidian 中文论坛疑问解答区（Discourse 分类 ID=6；注意不要误用 c/questions/5.rss 公告区）",
    ),
    SourceConfig(
        name="hn_ask",
        parser="hacker_news",
        url="https://hn.algolia.com/api/v1/search_by_date?tags=ask_hn&hitsPerPage=15",
        ask_only=True,
        enabled=True,
        note="Hacker News Ask HN（官方 Algolia 搜索 API）",
    ),
    SourceConfig(
        name="github_issues",
        parser="github_issues",
        url="https://api.github.com/search/issues?q=is:issue+is:open+help+wanted+automation+-Backlog+-QUEUE+-Registry&sort=updated&order=desc&per_page=15",
        ask_only=False,
        enabled=True,
        note="GitHub 公开自动化求助 Issues（已排除内部看板关键词）",
    ),
    SourceConfig(
        name="softwarerecs_se",
        parser="stackexchange",
        url="https://api.stackexchange.com/2.3/questions?order=desc&sort=activity&site=softwarerecs&pagesize=15&filter=withbody",
        ask_only=True,
        enabled=True,
        note="Software Recommendations Stack Exchange（官方开放 API，免密钥）",
    ),
)


def default_state_dir() -> Path:
    """默认持久化状态目录（跨对话共享 14 天去重历史与 7 天 GitHub 缓存）。"""
    override = str(os.environ.get("VIBE_RADAR_STATE_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".vibe-radar"


def default_config() -> RadarConfig:
    return RadarConfig(sources=DEFAULT_SOURCES)


def default_config_dict() -> dict[str, Any]:
    return default_config().to_dict()


def env_template_text() -> str:
    return (
        "# Vibe Radar 环境变量模板（复制为 .env 后按需填写）\n"
        "# 不填 OPENAI_API_KEY 也可正常运行：自动切换为零密钥确定性规则模式（--no-llm）\n\n"
        "# 标准 OpenAI 兼容接口（支持 DeepSeek / 硅基流动 / OpenAI / 本地 Ollama 等）\n"
        "OPENAI_API_KEY=\n"
        "OPENAI_BASE_URL=https://api.openai.com/v1\n"
        "OPENAI_MODEL=gpt-4o-mini\n\n"
        "# 可选：GitHub Personal Access Token（用于提升 GitHub 蓝海查重接口限额）\n"
        "# 如本机已登录 `gh` CLI，可留空自动复用 gh 鉴权\n"
        "GITHUB_TOKEN=\n"
    )


def _is_disallowed_host(host: str) -> bool:
    normalized = host.lower().strip(".")
    return any(
        normalized == domain or normalized.endswith(f".{domain}")
        for domain in DISALLOWED_DOMAINS
    )


def validate_source(src: SourceConfig) -> SourceConfig:
    """校验单个数据源均为合规公开 HTTP(S) 源，拒绝禁止商用或非官方采集平台。"""
    if not src.name or not src.name.strip():
        raise ValueError("Source name must be non-empty")
    if src.parser not in SUPPORTED_PARSERS:
        raise ValueError(
            f"Unsupported parser '{src.parser}' for source '{src.name}'. "
            f"Supported: {', '.join(SUPPORTED_PARSERS)}"
        )
    parsed = urlparse(src.url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Unsupported or invalid source URL for '{src.name}': {src.url}")
    if _is_disallowed_host(parsed.hostname):
        raise ValueError(
            f"Disallowed platform for '{src.name}': {parsed.hostname} "
            "(Vibe Radar only supports lawful public RSS / official open APIs)"
        )
    return src


def validate_sources(sources: Sequence[SourceConfig]) -> list[SourceConfig]:
    return [validate_source(src) for src in sources]


def _parse_int(value: Any, default: int, *, minimum: int, name: str) -> int:
    if value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid integer for '{name}': {value!r}") from exc
    if parsed < minimum:
        raise ValueError(f"'{name}' must be >= {minimum}, got {parsed}")
    return parsed


def load_config(path: Path | None = None) -> RadarConfig:
    """加载并校验 JSON 配置文件；缺省字段自动合并内置默认值。"""
    defaults = default_config()
    if path is None:
        return defaults
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"Config file must contain a JSON object: {path}")

    raw_sources = raw.get("sources")
    if raw_sources is None:
        sources = defaults.sources
    else:
        if not isinstance(raw_sources, list):
            raise ValueError("'sources' must be a list")
        parsed_sources: list[SourceConfig] = []
        for idx, entry in enumerate(raw_sources):
            if not isinstance(entry, dict):
                raise ValueError(f"Source entry #{idx} must be a JSON object")
            src = SourceConfig(
                name=str(entry.get("name") or "").strip(),
                url=str(entry.get("url") or "").strip(),
                parser=str(entry.get("parser") or "rss").strip().lower(),
                ask_only=bool(entry.get("ask_only", False)),
                enabled=bool(entry.get("enabled", True)),
                note=str(entry.get("note") or "").strip(),
            )
            validate_source(src)
            parsed_sources.append(src)
        sources = tuple(parsed_sources)

    gh_raw = raw.get("github_gate") or {}
    if not isinstance(gh_raw, dict):
        raise ValueError("'github_gate' must be an object")
    github_gate = GitHubGateConfig(
        min_stars=_parse_int(gh_raw.get("min_stars"), defaults.github_gate.min_stars, minimum=1, name="github_gate.min_stars"),
        active_stars=_parse_int(gh_raw.get("active_stars"), defaults.github_gate.active_stars, minimum=1, name="github_gate.active_stars"),
        active_days=_parse_int(gh_raw.get("active_days"), defaults.github_gate.active_days, minimum=0, name="github_gate.active_days"),
        cache_ttl_days=_parse_int(gh_raw.get("cache_ttl_days"), defaults.github_gate.cache_ttl_days, minimum=0, name="github_gate.cache_ttl_days"),
        prefer_gh_cli=bool(gh_raw.get("prefer_gh_cli", defaults.github_gate.prefer_gh_cli)),
        search_limit=_parse_int(gh_raw.get("search_limit"), defaults.github_gate.search_limit, minimum=1, name="github_gate.search_limit"),
        min_repo_size_kb=_parse_int(gh_raw.get("min_repo_size_kb"), defaults.github_gate.min_repo_size_kb, minimum=0, name="github_gate.min_repo_size_kb"),
        max_blocking_repos=_parse_int(gh_raw.get("max_blocking_repos"), defaults.github_gate.max_blocking_repos, minimum=1, name="github_gate.max_blocking_repos"),
        per_query_blocking_quota=_parse_int(gh_raw.get("per_query_blocking_quota"), defaults.github_gate.per_query_blocking_quota, minimum=1, name="github_gate.per_query_blocking_quota"),
    )

    flt_raw = raw.get("filters") or {}
    if not isinstance(flt_raw, dict):
        raise ValueError("'filters' must be an object")
    blocked_raw = flt_raw.get("blocked_keywords") or []
    extra_ask_raw = flt_raw.get("extra_ask_sources") or []
    if not isinstance(blocked_raw, list) or not isinstance(extra_ask_raw, list):
        raise ValueError("'filters.blocked_keywords' and 'filters.extra_ask_sources' must be lists")
    filters = FilterConfig(
        blocked_keywords=tuple(str(k).strip() for k in blocked_raw if str(k).strip()),
        extra_ask_sources=tuple(str(s).strip() for s in extra_ask_raw if str(s).strip()),
    )

    radar_raw = raw.get("radar") or {}
    if not isinstance(radar_raw, dict):
        raise ValueError("'radar' must be an object")
    radar = RadarSettings(
        dedupe_days=_parse_int(radar_raw.get("dedupe_days"), defaults.radar.dedupe_days, minimum=0, name="radar.dedupe_days"),
        history_retention_days=_parse_int(radar_raw.get("history_retention_days"), defaults.radar.history_retention_days, minimum=1, name="radar.history_retention_days"),
        max_backups=_parse_int(radar_raw.get("max_backups"), defaults.radar.max_backups, minimum=0, name="radar.max_backups"),
    )

    return RadarConfig(
        sources=sources,
        github_gate=github_gate,
        filters=filters,
        radar=radar,
    )


def save_config(config: RadarConfig, path: Path) -> None:
    """校验并原子写入 JSON 配置文件。"""
    validate_sources(config.sources)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(config.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def load_dotenv(
    env_path: Path,
    *,
    environ: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    """轻量读取 .env 文件，不覆盖已有环境变量，返回本次实际写入的键值。"""
    if not env_path.exists() or not env_path.is_file():
        return {}
    target = os.environ if environ is None else environ
    applied: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key not in target or target[key] == "":
            if value:
                target[key] = value
                applied[key] = value
    return applied
