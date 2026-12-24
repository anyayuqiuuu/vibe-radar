"""Vibe Radar 核心数据模型（纯标准库只读值对象）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class OpportunitySourceLink:
    source: str
    title: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class GitHubRepoMatch:
    full_name: str
    stars: int
    url: str
    updated_at: str = ""
    pushed_at: str = ""
    size_kb: int | None = None
    description: str = ""
    matched_query: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GitHubCheckResult:
    status: Literal["clear", "mature_found", "error"]
    queries: list[str]
    blocking_repos: list[GitHubRepoMatch] = field(default_factory=list)
    top_related_repos: list[GitHubRepoMatch] = field(default_factory=list)
    error: str | None = None
    checked_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "queries": list(self.queries),
            "blocking_repos": [r.to_dict() for r in self.blocking_repos],
            "top_related_repos": [r.to_dict() for r in self.top_related_repos],
            "error": self.error,
            "checked_at": self.checked_at,
        }

    def format_summary(self) -> str:
        q_text = " / ".join(self.queries[:3]) if self.queries else "无检索词"
        if self.status == "mature_found" and self.blocking_repos:
            top = self.blocking_repos[0]
            return f"已拦截：GitHub 存在成熟项目 {top.full_name}（{top.stars}★）"
        if self.status == "error":
            return f"未通过校验（GitHub 检索失败：{self.error or '未知错误'}）"
        if self.top_related_repos:
            top = self.top_related_repos[0]
            return (
                f"已核验无成熟开源竞品（检索：{q_text}；最高相关仅 "
                f"{top.full_name} {top.stars}★）"
            )
        return f"已核验无成熟开源竞品（检索：{q_text}；未发现活跃高星同类项目）"


@dataclass(frozen=True)
class OpportunityCandidate:
    topic_key: str
    title: str
    pain_summary: str
    source_links: list[OpportunitySourceLink]
    target_buyers: str
    mvp_plan: str
    monetization: str
    alternatives_and_risks: str
    github_search_queries: list[str]
    score: int
    mentions: int = 1


@dataclass(frozen=True)
class OpportunityProposal:
    title: str
    topic_key: str
    pain_summary: str
    source_links: list[OpportunitySourceLink]
    target_buyers: str
    mvp_plan: str
    monetization: str
    alternatives_and_risks: str
    score: int
    mentions: int = 1
    heat_spike: bool = False
    github_check: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["source_links"] = [s.to_dict() for s in self.source_links]
        return data


@dataclass(frozen=True)
class OpportunityBackup:
    title: str
    topic_key: str
    one_liner: str
    source_url: str
    score: int = 0
    github_check_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OpportunityRadarResult:
    status: str
    work_date: str
    primary: OpportunityProposal | None
    backups: list[OpportunityBackup] = field(default_factory=list)
    skipped_recent_topics: list[str] = field(default_factory=list)
    skipped_mature_github: list[dict[str, Any]] = field(default_factory=list)
    unverified_candidates: list[dict[str, Any]] = field(default_factory=list)
    fetch_errors: list[dict[str, str]] = field(default_factory=list)
    filtered_noise_count: int = 0
    qualified_pain_count: int = 0
    extractor_mode: str = "rule"
    extractor_error: str | None = None
    reference_pain_links: list[dict[str, str]] = field(default_factory=list)
    json_path: str = ""
    markdown_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "work_date": self.work_date,
            "primary": self.primary.to_dict() if self.primary else None,
            "backups": [b.to_dict() for b in self.backups],
            "skipped_recent_topics": list(self.skipped_recent_topics),
            "skipped_mature_github": list(self.skipped_mature_github),
            "unverified_candidates": list(self.unverified_candidates),
            "fetch_errors": list(self.fetch_errors),
            "filtered_noise_count": self.filtered_noise_count,
            "qualified_pain_count": self.qualified_pain_count,
            "extractor_mode": self.extractor_mode,
            "extractor_error": self.extractor_error,
            "reference_pain_links": list(self.reference_pain_links),
            "json_path": self.json_path,
            "markdown_path": self.markdown_path,
        }
