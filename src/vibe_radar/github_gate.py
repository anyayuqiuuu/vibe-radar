"""Layer 4 GitHub 成熟开源项目拦截门禁：精度过滤、垃圾仓剔除、7 天缓存、代理透传与失败闭环。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request

from vibe_radar.config import GitHubGateConfig
from vibe_radar.fetcher import resolve_github_token
from vibe_radar.llm import normalize_search_queries
from vibe_radar.models import GitHubCheckResult, GitHubRepoMatch, OpportunityCandidate

logger = logging.getLogger(__name__)

GITHUB_QUERY_TIMEOUT_SECONDS = 20.0
GITHUB_CACHE_SCHEMA_VERSION = 2
GITHUB_LIVE_QUERY_INTERVAL_SECONDS = 0.35
GITHUB_RATE_LIMIT_RETRY_SLEEP_SECONDS = 2.0

GitHubQueryRunner = Callable[[str], list[dict[str, Any]]]
GitHubMaturityChecker = Callable[[list[str], date], GitHubCheckResult]
GitHubCompetitorJudge = Callable[
    [OpportunityCandidate, list[GitHubRepoMatch]], list[GitHubRepoMatch]
]
BatchGitHubCompetitorJudge = Callable[
    [Sequence[tuple[OpportunityCandidate, list[GitHubRepoMatch]]]],
    dict[str, list[GitHubRepoMatch]],
]

_NON_PRODUCT_REPO_RE = re.compile(
    r"(?:^awesome[-_]|[-_]awesome$|\bawesome\b|\bcurated\s+list\b|\broadmap\b|\bcheatsheet\b|"
    r"\binterview\b|\btutorial\b|\bmega\s+project\s+list\b|合集|导航站?|资源大全|面试题)",
    re.IGNORECASE,
)

_GENERIC_QUERY_WORDS = frozenset(
    {
        "tool",
        "tools",
        "app",
        "apps",
        "gui",
        "cli",
        "desktop",
        "local",
        "offline",
        "open",
        "source",
        "opensource",
        "free",
        "windows",
        "win",
        "win10",
        "win11",
        "mac",
        "macos",
        "linux",
        "plugin",
        "plugins",
        "script",
        "scripts",
        "helper",
        "manager",
        "utility",
        "auto",
        "automatic",
        "automation",
        "batch",
        "simple",
        "lightweight",
        "alternative",
        "alternatives",
        "replacement",
        "clone",
        "similar",
        "工具",
        "软件",
        "插件",
        "脚本",
        "本地",
        "离线",
        "开源",
        "免费",
        "桌面",
        "小工具",
        "助手",
        "自动",
        "自动化",
        "批量",
        "平替",
        "替代",
        "替代品",
    }
)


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


def resolve_proxy_env(
    *,
    environ: Mapping[str, str] | None = None,
    getproxies_fn: Callable[[], dict[str, str]] = urllib.request.getproxies,
) -> dict[str, str]:
    """继承当前环境变量；若未显式配置代理，则自动读取系统代理供 gh 子进程使用。"""
    env = dict(os.environ if environ is None else environ)
    if not any(env.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")):
        proxies = getproxies_fn()
        http_p = proxies.get("http")
        https_p = proxies.get("https") or http_p
        if http_p:
            env["HTTP_PROXY"] = http_p
        if https_p:
            env["HTTPS_PROXY"] = https_p
    return env


def search_github_via_gh(
    query: str,
    *,
    timeout: float = GITHUB_QUERY_TIMEOUT_SECONDS,
    limit: int = 25,
) -> list[dict[str, Any]]:
    gh_bin = shutil.which("gh")
    if not gh_bin:
        raise FileNotFoundError("gh CLI not found on PATH")
    cmd = [
        gh_bin,
        "search",
        "repos",
        query,
        "--match",
        "name,description",
        "--sort",
        "stars",
        "--limit",
        str(max(1, limit)),
        "--json",
        "fullName,stargazersCount,pushedAt,updatedAt,isArchived,size,description,url",
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=resolve_proxy_env(),
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode != 0:
        err_msg = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"gh search failed (exit={res.returncode}): {err_msg[:200]}")
    parsed = json.loads(res.stdout or "[]")
    if not isinstance(parsed, list):
        raise RuntimeError("gh search returned non-list JSON")
    repos: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        raw_desc = str(item.get("description") or "").strip()
        size_val = item.get("size")
        repos.append(
            {
                "full_name": str(item.get("fullName") or "").strip(),
                "stars": int(item.get("stargazersCount") or 0),
                "pushed_at": str(item.get("pushedAt") or "").strip(),
                "updated_at": str(item.get("updatedAt") or "").strip(),
                "is_archived": bool(item.get("isArchived", False)),
                "size_kb": int(size_val) if isinstance(size_val, (int, float)) else None,
                "description": raw_desc[:400],
                "description_length": len(raw_desc),
                "url": str(item.get("url") or "").strip(),
            }
        )
    return repos


def search_github_via_rest(
    query: str,
    *,
    timeout: float = GITHUB_QUERY_TIMEOUT_SECONDS,
    limit: int = 25,
) -> list[dict[str, Any]]:
    scoped_query = f"{query} in:name,description"
    encoded = urllib.parse.urlencode(
        {"q": scoped_query, "sort": "stars", "order": "desc", "per_page": max(1, limit)}
    )
    url = f"https://api.github.com/search/repositories?{encoded}"
    headers = {
        "User-Agent": "vibe-radar/0.2",
        "Accept": "application/vnd.github+json",
    }
    token = resolve_github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("items") if isinstance(data, dict) else []
    repos: list[dict[str, Any]] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        raw_desc = str(item.get("description") or "").strip()
        size_val = item.get("size")
        repos.append(
            {
                "full_name": str(item.get("full_name") or "").strip(),
                "stars": int(item.get("stargazers_count") or 0),
                "pushed_at": str(item.get("pushed_at") or "").strip(),
                "updated_at": str(item.get("updated_at") or "").strip(),
                "is_archived": bool(item.get("archived", False)),
                "size_kb": int(size_val) if isinstance(size_val, (int, float)) else None,
                "description": raw_desc[:400],
                "description_length": len(raw_desc),
                "url": str(item.get("html_url") or "").strip(),
            }
        )
    return repos


def make_default_github_query_runner(
    *,
    prefer_gh_cli: bool = True,
    search_limit: int = 25,
) -> GitHubQueryRunner:
    """有 GITHUB_TOKEN 时优先走 REST API；否则在 prefer_gh_cli 时优先走 gh CLI 并回退 REST API。"""

    def _run(query: str) -> list[dict[str, Any]]:
        has_env_token = bool(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"))
        if has_env_token or not prefer_gh_cli:
            try:
                return search_github_via_rest(query, limit=search_limit)
            except Exception as rest_exc:  # noqa: BLE001
                if prefer_gh_cli and shutil.which("gh"):
                    logger.debug("REST search failed for %r (%s), trying gh CLI", query, rest_exc)
                    return search_github_via_gh(query, limit=search_limit)
                raise
        try:
            return search_github_via_gh(query, limit=search_limit)
        except Exception as gh_exc:  # noqa: BLE001
            logger.debug("gh search failed for %r (%s), falling back to REST API", query, gh_exc)
            return search_github_via_rest(query, limit=search_limit)

    return _run


def _token_matches_haystack(token: str, haystack: str) -> bool:
    if token in haystack:
        return True
    if re.fullmatch(r"[a-z]{6,}", token):
        for suffix in ("ation", "ing", "ator", "er", "or", "es", "ed", "s"):
            if token.endswith(suffix) and len(token) - len(suffix) >= 4:
                if token[: -len(suffix)] in haystack:
                    return True
    if re.fullmatch(r"[\u4e00-\u9fff]{4,}", token):
        return token[:2] in haystack and token[-2:] in haystack
    return False


def _extract_query_tokens(query: str) -> tuple[list[str], list[str]]:
    raw_tokens = re.findall(
        r"[a-zA-Z0-9][a-zA-Z0-9._+-]*|[\u4e00-\u9fff]{2,}", query.lower()
    )
    deduped = list(dict.fromkeys(tok for tok in raw_tokens if len(tok) >= 2))
    distinctive = [t for t in deduped if t not in _GENERIC_QUERY_WORDS]
    return deduped, distinctive


def _is_non_product_repo(full_name: str, description: str) -> bool:
    repo_short = full_name.split("/")[-1] if "/" in full_name else full_name
    return bool(
        _NON_PRODUCT_REPO_RE.search(repo_short)
        or _NON_PRODUCT_REPO_RE.search(description[:250])
    )


def _is_relevant_repo(
    query: str,
    repo: dict[str, Any],
    *,
    min_repo_size_kb: int = 5,
) -> bool:
    full_name = str(repo.get("full_name") or "").strip()
    description = str(repo.get("description") or "").strip()[:400]
    desc_len = int(repo.get("description_length") or len(description))
    if not full_name:
        return False
    # 排除超长关键词堆砌的资料合集 / SEO 垃圾仓
    if desc_len > 1000:
        return False
    # 排除仅含 README 的极小空壳/概念仓（当 API 返回了 size_kb 时生效）
    size_kb = repo.get("size_kb")
    if size_kb is not None and min_repo_size_kb > 0:
        try:
            if int(size_kb) < min_repo_size_kb:
                return False
        except (TypeError, ValueError):
            pass
    if _is_non_product_repo(full_name, description):
        return False

    haystack = f"{full_name} {description}".lower()
    all_tokens, distinctive = _extract_query_tokens(query)
    if not all_tokens:
        return False
    if distinctive:
        matched_distinctive = sum(
            1 for tok in distinctive if _token_matches_haystack(tok, haystack)
        )
        required = min(len(distinctive), 2)
        return matched_distinctive >= required
    matched_all = sum(1 for tok in all_tokens if _token_matches_haystack(tok, haystack))
    return matched_all >= min(len(all_tokens), 2)


def _is_repo_mature(
    repo: dict[str, Any], *, run_day: date, gate_config: GitHubGateConfig
) -> bool:
    if repo.get("is_archived"):
        return False
    stars = int(repo.get("stars") or 0)
    if stars >= gate_config.min_stars:
        return True
    if stars >= gate_config.active_stars:
        # 优先使用真实代码提交时间 pushed_at，避免路人点星刷新 updated_at 把多年僵尸仓误判为活跃
        activity_raw = str(repo.get("pushed_at") or repo.get("updated_at") or "").strip()
        if len(activity_raw) >= 10:
            try:
                activity_day = date.fromisoformat(activity_raw[:10])
                if (run_day - activity_day).days <= gate_config.active_days:
                    return True
            except ValueError:
                pass
    return False


def evaluate_github_repos(
    queries: list[str],
    repos_by_query: dict[str, list[dict[str, Any]]],
    *,
    run_day: date,
    gate_config: GitHubGateConfig | None = None,
    errors: list[str] | None = None,
) -> GitHubCheckResult:
    """对检索到的 GitHub 仓库做去重、相关性校验、按槽均衡取样与成熟度判定（失败闭环）。"""
    cfg = gate_config or GitHubGateConfig()
    now_iso = datetime.now(timezone.utc).isoformat()
    blocking_by_name: dict[str, GitHubRepoMatch] = {}
    blocking_per_query: dict[str, list[GitHubRepoMatch]] = {}
    related_by_name: dict[str, GitHubRepoMatch] = {}

    for query in queries:
        q_blocking: dict[str, GitHubRepoMatch] = {}
        for repo in repos_by_query.get(query, []):
            if repo.get("is_archived"):
                continue
            if not _is_relevant_repo(query, repo, min_repo_size_kb=cfg.min_repo_size_kb):
                continue
            full_name = str(repo.get("full_name") or "").strip()
            raw_size = repo.get("size_kb")
            size_kb = int(raw_size) if isinstance(raw_size, (int, float)) else None
            match = GitHubRepoMatch(
                full_name=full_name,
                stars=int(repo.get("stars") or 0),
                url=str(repo.get("url") or "").strip(),
                updated_at=str(repo.get("updated_at") or "").strip(),
                pushed_at=str(repo.get("pushed_at") or "").strip(),
                size_kb=size_kb,
                description=str(repo.get("description") or "").strip()[:160],
                matched_query=query,
            )
            if _is_repo_mature(repo, run_day=run_day, gate_config=cfg):
                prev = blocking_by_name.get(full_name)
                if prev is None or match.stars > prev.stars:
                    blocking_by_name[full_name] = match
                q_prev = q_blocking.get(full_name)
                if q_prev is None or match.stars > q_prev.stars:
                    q_blocking[full_name] = match
            else:
                prev = related_by_name.get(full_name)
                if prev is None or match.stars > prev.stars:
                    related_by_name[full_name] = match
        if q_blocking:
            blocking_per_query[query] = sorted(
                q_blocking.values(), key=lambda r: r.stars, reverse=True
            )

    # 按检索槽均衡保底取样，防止单个噪音中文槽的高星无关仓把英文/细分槽真实竞品挤出上限
    selected_blocking: dict[str, GitHubRepoMatch] = {}
    for query in queries:
        for match in blocking_per_query.get(query, [])[: cfg.per_query_blocking_quota]:
            prev = selected_blocking.get(match.full_name)
            if prev is None or match.stars > prev.stars:
                selected_blocking[match.full_name] = match
    for match in sorted(blocking_by_name.values(), key=lambda r: r.stars, reverse=True):
        if len(selected_blocking) >= cfg.max_blocking_repos:
            break
        if match.full_name not in selected_blocking:
            selected_blocking[match.full_name] = match

    blocking = sorted(selected_blocking.values(), key=lambda r: r.stars, reverse=True)[
        : cfg.max_blocking_repos
    ]
    related = sorted(related_by_name.values(), key=lambda r: r.stars, reverse=True)[:5]
    err_text = "；".join(errors[:2]) if errors else None

    if blocking:
        return GitHubCheckResult(
            status="mature_found",
            queries=list(queries),
            blocking_repos=blocking,
            top_related_repos=related,
            error=err_text,
            checked_at=now_iso,
        )
    if errors:
        return GitHubCheckResult(
            status="error",
            queries=list(queries),
            top_related_repos=related,
            error=err_text,
            checked_at=now_iso,
        )
    return GitHubCheckResult(
        status="clear",
        queries=list(queries),
        top_related_repos=related,
        checked_at=now_iso,
    )


def _load_github_cache(
    cache_path: Path | None, run_day: date, ttl_days: int
) -> dict[str, dict[str, Any]]:
    if cache_path is None or ttl_days <= 0:
        return {}
    data = _load_json_dict(cache_path)
    if not data or not isinstance(data.get("entries"), dict):
        return {}
    # 拒绝旧版（无 pushed_at / size_kb 或截断于 limit=8）缓存，自动无缝刷新
    if int(data.get("schema_version") or 1) < GITHUB_CACHE_SCHEMA_VERSION:
        return {}
    cutoff = run_day - timedelta(days=ttl_days)
    fresh: dict[str, dict[str, Any]] = {}
    for q_key, entry in data["entries"].items():
        if not isinstance(entry, dict) or not isinstance(entry.get("repos"), list):
            continue
        cached_date = str(entry.get("cached_date") or "").strip()
        try:
            if date.fromisoformat(cached_date[:10]) >= cutoff:
                fresh[str(q_key)] = entry
        except ValueError:
            continue
    return fresh


def _save_github_cache(cache_path: Path, entries: dict[str, dict[str, Any]]) -> None:
    _atomic_write_json(
        cache_path,
        {"schema_version": GITHUB_CACHE_SCHEMA_VERSION, "entries": entries},
    )


def _is_github_rate_limit_error(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError) and exc.code in (403, 429):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg for tok in ("403", "429", "rate limit", "secondary rate limit")
    )


def make_github_maturity_checker(
    *,
    cache_path: Path | None = None,
    gate_config: GitHubGateConfig | None = None,
    query_runner: GitHubQueryRunner | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    short_circuit: bool = False,
) -> GitHubMaturityChecker:
    """构建带本地 TTL 缓存的 GitHub 成熟项目查重器（默认跑全全部查询槽 + 节流与 403/429 单次退避重试）。"""
    cfg = gate_config or GitHubGateConfig()
    runner = query_runner or make_default_github_query_runner(
        prefer_gh_cli=cfg.prefer_gh_cli,
        search_limit=cfg.search_limit,
    )

    def _check(queries: list[str], run_day: date) -> GitHubCheckResult:
        norm_queries = normalize_search_queries(queries)
        if not norm_queries:
            return GitHubCheckResult(
                status="error",
                queries=[],
                error="缺少有效 GitHub 查重检索词",
                checked_at=datetime.now(timezone.utc).isoformat(),
            )

        cache = _load_github_cache(cache_path, run_day, cfg.cache_ttl_days)
        cache_dirty = False
        repos_by_query: dict[str, list[dict[str, Any]]] = {}
        errors: list[str] = []
        live_calls = 0

        for query in norm_queries:
            q_key = query.casefold()
            cached_entry = cache.get(q_key)
            if cached_entry is not None:
                repos_by_query[query] = cached_entry["repos"]
            else:
                if live_calls > 0:
                    sleep_fn(GITHUB_LIVE_QUERY_INTERVAL_SECONDS)
                live_calls += 1
                repos: list[dict[str, Any]] | None = None
                last_exc: Exception | None = None
                for attempt in range(2):
                    try:
                        repos = runner(query)
                        last_exc = None
                        break
                    except Exception as exc:  # noqa: BLE001
                        last_exc = exc
                        if attempt == 0 and _is_github_rate_limit_error(exc):
                            logger.warning(
                                "GitHub search rate-limited for %r (%s); backing off %.1fs and retrying once",
                                query,
                                exc,
                                GITHUB_RATE_LIMIT_RETRY_SLEEP_SECONDS,
                            )
                            sleep_fn(GITHUB_RATE_LIMIT_RETRY_SLEEP_SECONDS)
                            continue
                        break

                if last_exc is not None or repos is None:
                    errors.append(f"{query}: {last_exc}")
                    repos_by_query[query] = []
                else:
                    repos_by_query[query] = repos
                    if cache_path is not None and cfg.cache_ttl_days > 0:
                        cache[q_key] = {
                            "query": query,
                            "cached_date": run_day.isoformat(),
                            "repos": repos,
                        }
                        cache_dirty = True

            if short_circuit:
                partial = evaluate_github_repos(
                    [query], {query: repos_by_query[query]}, run_day=run_day, gate_config=cfg
                )
                if partial.status == "mature_found":
                    if cache_dirty and cache_path is not None:
                        _save_github_cache(cache_path, cache)
                    return evaluate_github_repos(
                        norm_queries,
                        repos_by_query,
                        run_day=run_day,
                        gate_config=cfg,
                        errors=errors,
                    )

        if cache_dirty and cache_path is not None:
            _save_github_cache(cache_path, cache)
        return evaluate_github_repos(
            norm_queries,
            repos_by_query,
            run_day=run_day,
            gate_config=cfg,
            errors=errors,
        )

    return _check


def check_idea_on_github(
    idea_title: str,
    queries: list[str],
    *,
    pain_summary: str = "",
    run_day: date | None = None,
    gate_config: GitHubGateConfig | None = None,
    cache_path: Path | None = None,
    checker: GitHubMaturityChecker | None = None,
    competitor_judge: GitHubCompetitorJudge | None = None,
) -> dict[str, Any]:
    """针对单个产品点子执行独立红海核验（全 3 槽 + 可选语义复核 + 严格失败闭环）。"""
    day = run_day or date.today()
    cfg = gate_config or GitHubGateConfig()
    active_checker = checker or make_github_maturity_checker(
        cache_path=cache_path,
        gate_config=cfg,
        short_circuit=False,
    )

    gh_check = active_checker(queries, day)
    dismissed: list[GitHubRepoMatch] = []
    judge_error: str | None = None
    judge_mode = "none"

    if gh_check.status == "mature_found" and competitor_judge is not None:
        judge_mode = "semantic"
        synthetic_cand = OpportunityCandidate(
            topic_key="adhoc_idea",
            title=idea_title,
            pain_summary=pain_summary or idea_title,
            source_links=[],
            target_buyers="",
            mvp_plan=pain_summary or idea_title,
            monetization="",
            alternatives_and_risks="",
            github_search_queries=gh_check.queries,
            score=15,
        )
        try:
            confirmed = competitor_judge(synthetic_cand, gh_check.blocking_repos)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Competitor judge failed (%s); keeping raw blocking repos (fail-closed)", exc)
            judge_error = str(exc)
            confirmed = gh_check.blocking_repos
        else:
            confirmed_names = {r.full_name.casefold() for r in confirmed}
            dismissed = [
                r for r in gh_check.blocking_repos if r.full_name.casefold() not in confirmed_names
            ]
            if not confirmed:
                if gh_check.error:
                    gh_check = GitHubCheckResult(
                        status="error",
                        queries=gh_check.queries,
                        blocking_repos=[],
                        top_related_repos=gh_check.top_related_repos,
                        error=gh_check.error,
                        checked_at=gh_check.checked_at,
                    )
                else:
                    gh_check = GitHubCheckResult(
                        status="clear",
                        queries=gh_check.queries,
                        blocking_repos=[],
                        top_related_repos=gh_check.top_related_repos,
                        checked_at=gh_check.checked_at,
                    )
            else:
                gh_check = GitHubCheckResult(
                    status="mature_found",
                    queries=gh_check.queries,
                    blocking_repos=confirmed,
                    top_related_repos=gh_check.top_related_repos,
                    error=gh_check.error,
                    checked_at=gh_check.checked_at,
                )

    return {
        "idea_title": idea_title,
        "status": gh_check.status,
        "summary": gh_check.format_summary(),
        "queries": list(gh_check.queries),
        "blocking_repos": [r.to_dict() for r in gh_check.blocking_repos],
        "dismissed_by_judge": [r.to_dict() for r in dismissed],
        "top_related_repos": [r.to_dict() for r in gh_check.top_related_repos],
        "error": gh_check.error,
        "judge_mode": judge_mode,
        "judge_error": judge_error,
        "checked_at": gh_check.checked_at,
    }


def _extract_batch_idea_queries(spec: Mapping[str, Any]) -> list[str]:
    raw_list: list[Any] = []
    for field_name in ("core_category_zh", "core_category_en", "niche_query"):
        val = spec.get(field_name)
        if isinstance(val, str) and val.strip():
            raw_list.append(val)
    raw_queries = spec.get("queries")
    if isinstance(raw_queries, str):
        raw_list.extend(re.split(r"[,，;；]+", raw_queries))
    elif isinstance(raw_queries, (list, tuple)):
        raw_list.extend(raw_queries)
    return normalize_search_queries(raw_list)


def check_ideas_batch(
    ideas: Sequence[Mapping[str, Any]],
    *,
    run_day: date | None = None,
    gate_config: GitHubGateConfig | None = None,
    cache_path: Path | None = None,
    checker: GitHubMaturityChecker | None = None,
    competitor_judge: GitHubCompetitorJudge | None = None,
    batch_competitor_judge: BatchGitHubCompetitorJudge | None = None,
) -> dict[str, Any]:
    """批量对多个候选点子执行全 3 槽 GitHub 红海查重（共享本地缓存 + 可选批量语义复核）。"""
    day = run_day or date.today()
    cfg = gate_config or GitHubGateConfig()
    active_checker = checker or make_github_maturity_checker(
        cache_path=cache_path,
        gate_config=cfg,
        short_circuit=False,
    )

    prepared: list[tuple[str, str, str, list[str], GitHubCheckResult]] = []
    seen_ids: set[str] = set()
    for idx, spec in enumerate(ideas, start=1):
        if not isinstance(spec, Mapping):
            continue
        raw_id = str(spec.get("id") or spec.get("topic_key") or f"idea_{idx}").strip()
        idea_id = raw_id if raw_id not in seen_ids else f"{raw_id}_{idx}"
        seen_ids.add(idea_id)
        title = str(spec.get("title") or spec.get("idea_title") or spec.get("idea") or idea_id).strip()
        pain = str(spec.get("pain") or spec.get("pain_summary") or title).strip()
        queries = _extract_batch_idea_queries(spec)
        gh_check = active_checker(queries, day)
        prepared.append((idea_id, title, pain, queries, gh_check))

    mature_pairs: list[tuple[OpportunityCandidate, list[GitHubRepoMatch]]] = []
    for idea_id, title, pain, _queries, gh_check in prepared:
        if gh_check.status == "mature_found":
            mature_pairs.append(
                (
                    OpportunityCandidate(
                        topic_key=idea_id,
                        title=title,
                        pain_summary=pain,
                        source_links=[],
                        target_buyers="",
                        mvp_plan=pain,
                        monetization="",
                        alternatives_and_risks="",
                        github_search_queries=gh_check.queries,
                        score=15,
                    ),
                    gh_check.blocking_repos,
                )
            )

    judged_map: dict[str, list[GitHubRepoMatch]] = {}
    judge_errors: dict[str, str] = {}
    judge_mode = "none"
    if mature_pairs:
        if batch_competitor_judge is not None:
            judge_mode = "semantic_batch"
            try:
                judged_map = batch_competitor_judge(mature_pairs)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Batch competitor judge failed (%s); keeping raw blocking repos", exc)
                for cand, repos in mature_pairs:
                    judged_map[cand.topic_key] = list(repos)
                    judge_errors[cand.topic_key] = str(exc)
        elif competitor_judge is not None:
            judge_mode = "semantic"
            for cand, repos in mature_pairs:
                try:
                    judged_map[cand.topic_key] = competitor_judge(cand, repos)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Competitor judge failed for %s (%s); keeping raw blocking repos", cand.topic_key, exc)
                    judged_map[cand.topic_key] = list(repos)
                    judge_errors[cand.topic_key] = str(exc)

    results: list[dict[str, Any]] = []
    clear_count = 0
    mature_count = 0
    error_count = 0

    for idea_id, title, _pain, _queries, gh_check in prepared:
        dismissed: list[GitHubRepoMatch] = []
        j_err = judge_errors.get(idea_id)
        if gh_check.status == "mature_found" and judge_mode != "none":
            confirmed = judged_map.get(idea_id, gh_check.blocking_repos)
            confirmed_names = {r.full_name.casefold() for r in confirmed}
            dismissed = [
                r for r in gh_check.blocking_repos if r.full_name.casefold() not in confirmed_names
            ]
            if not confirmed:
                if gh_check.error:
                    gh_check = GitHubCheckResult(
                        status="error",
                        queries=gh_check.queries,
                        blocking_repos=[],
                        top_related_repos=gh_check.top_related_repos,
                        error=gh_check.error,
                        checked_at=gh_check.checked_at,
                    )
                else:
                    gh_check = GitHubCheckResult(
                        status="clear",
                        queries=gh_check.queries,
                        blocking_repos=[],
                        top_related_repos=gh_check.top_related_repos,
                        checked_at=gh_check.checked_at,
                    )
            else:
                gh_check = GitHubCheckResult(
                    status="mature_found",
                    queries=gh_check.queries,
                    blocking_repos=confirmed,
                    top_related_repos=gh_check.top_related_repos,
                    error=gh_check.error,
                    checked_at=gh_check.checked_at,
                )

        if gh_check.status == "clear":
            clear_count += 1
        elif gh_check.status == "mature_found":
            mature_count += 1
        else:
            error_count += 1

        results.append(
            {
                "id": idea_id,
                "idea_title": title,
                "status": gh_check.status,
                "summary": gh_check.format_summary(),
                "queries": list(gh_check.queries),
                "blocking_repos": [r.to_dict() for r in gh_check.blocking_repos],
                "dismissed_by_judge": [r.to_dict() for r in dismissed],
                "top_related_repos": [r.to_dict() for r in gh_check.top_related_repos],
                "error": gh_check.error,
                "judge_mode": judge_mode,
                "judge_error": j_err,
                "checked_at": gh_check.checked_at,
            }
        )

    return {
        "work_date": day.isoformat(),
        "cache_path": str(cache_path) if cache_path else None,
        "total": len(results),
        "clear_count": clear_count,
        "mature_found_count": mature_count,
        "error_count": error_count,
        "results": results,
    }
