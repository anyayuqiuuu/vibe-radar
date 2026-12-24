"""Vibe Radar CLI 入口：init / leads / check-github / check-batch / history / scan / sources / export-skill。"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from datetime import date
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Callable, Sequence

import vibe_radar
from vibe_radar import __version__
from vibe_radar.config import (
    GitHubGateConfig,
    RadarConfig,
    SUPPORTED_PARSERS,
    SourceConfig,
    default_config,
    default_state_dir,
    env_template_text,
    load_config,
    load_dotenv,
    save_config,
    validate_source,
)
from vibe_radar.fetcher import (
    HttpFetcher,
    _default_http_fetch,
    fetch_all_sources,
    fetch_source,
)
from vibe_radar.filters import (
    filter_pain_items,
    is_qualified_pain_item,
    rank_pain_items,
    strip_html,
)
from vibe_radar.github_gate import (
    GitHubMaturityChecker,
    check_idea_on_github,
    check_ideas_batch,
    make_github_maturity_checker,
)
from vibe_radar.history import (
    load_recent_history_bundle,
    normalize_source_url,
    prune_history,
    record_history_entry,
)
from vibe_radar.llm import (
    LLMConfig,
    OpenAICompatClient,
    generate_search_queries_for_idea,
    judge_github_competitors,
    judge_github_competitors_batch,
)
from vibe_radar.privacy import redact_text
from vibe_radar.radar import run_opportunity_radar

DEFAULT_CONFIG_FILENAME = "vibe-radar.json"
DEFAULT_OUT_DIR = Path("output")

_QUERY_SPLIT_RE = re.compile(r"[,，;；]+")
_DISCOURSE_CAT_RE = re.compile(r"/c/[^/\s]+/\d+\.(?:rss|json)|/c/\d+\.(?:rss|json)", re.IGNORECASE)

_EMBEDDED_RUNNER_SCRIPT = '''#!/usr/bin/env python3
"""Self-contained zero-PATH launcher for Vibe Radar CLI & AI Skill."""

from __future__ import annotations

from pathlib import Path
import sys


def _bootstrap_import_path() -> None:
    script_dir = Path(__file__).resolve().parent
    candidates = (
        script_dir / "lib",
        script_dir.parent / "src",
    )
    for root in candidates:
        if (root / "vibe_radar" / "__init__.py").is_file():
            root_str = str(root)
            if root_str not in sys.path:
                sys.path.insert(0, root_str)
            return


def main() -> int:
    _bootstrap_import_path()
    from vibe_radar.cli import main as cli_main

    return cli_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
'''

GitHubCheckerFactory = Callable[[Path | None, GitHubGateConfig, bool], GitHubMaturityChecker]
LLMClientFactory = Callable[[LLMConfig], OpenAICompatClient]


@dataclass(frozen=True)
class CliDeps:
    """可注入依赖缝（Seam），便于离线单测全覆盖 CLI 行为。"""

    http_fetcher: HttpFetcher = _default_http_fetch
    github_checker_factory: GitHubCheckerFactory | None = None
    llm_client_factory: LLMClientFactory = OpenAICompatClient


def _ensure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        enc = str(getattr(stream, "encoding", "") or "").lower()
        if enc not in ("utf-8", "utf8") and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _resolve_state_dir(state_dir_arg: str | None) -> Path:
    if state_dir_arg and str(state_dir_arg).strip():
        return Path(state_dir_arg).expanduser()
    return default_state_dir()


def _parse_cli_date(raw: str | None) -> tuple[date, str]:
    if raw and raw.strip():
        text = raw.strip()
        return date.fromisoformat(text[:10]), text
    today = date.today()
    return today, today.isoformat()


def _resolve_config_and_env(
    config_arg: str | None,
    *,
    state_dir: Path | None = None,
) -> tuple[RadarConfig, Path | None]:
    if config_arg:
        cfg_path = Path(config_arg)
        load_dotenv(cfg_path.parent / ".env")
        load_dotenv(Path(".env"))
        if state_dir is not None:
            load_dotenv(state_dir / ".env")
        return load_config(cfg_path), cfg_path

    load_dotenv(Path(".env"))
    if state_dir is not None:
        load_dotenv(state_dir / ".env")

    local_cfg = Path(DEFAULT_CONFIG_FILENAME)
    if local_cfg.exists():
        return load_config(local_cfg), local_cfg
    if state_dir is not None:
        global_cfg = state_dir / DEFAULT_CONFIG_FILENAME
        if global_cfg.exists():
            return load_config(global_cfg), global_cfg
    return default_config(), None


def _build_llm_client(
    *,
    no_llm: bool,
    model_override: str | None,
    deps: CliDeps,
) -> OpenAICompatClient | None:
    if no_llm:
        return None
    llm_cfg = LLMConfig.from_env(model_override=model_override)
    if llm_cfg is None:
        return None
    return deps.llm_client_factory(llm_cfg)


def _split_queries(raw_csv: str | None, extra: Sequence[str] | None) -> list[str]:
    queries: list[str] = []
    if raw_csv:
        for part in _QUERY_SPLIT_RE.split(raw_csv):
            q = part.strip()
            if q:
                queries.append(q)
    for item in extra or ():
        q = str(item).strip()
        if q:
            queries.append(q)
    return queries


def _read_json_input(path_arg: str) -> Any:
    if path_arg == "-":
        raw_text = sys.stdin.read()
        if raw_text.startswith("\ufeff"):
            raw_text = raw_text[1:]
        return json.loads(raw_text)
    return json.loads(Path(path_arg).read_text(encoding="utf-8-sig"))


def _load_leads_file(path: Path) -> list[dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        return [x for x in raw["items"] if isinstance(x, dict)]
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    raise ValueError(f"Unsupported leads JSON structure: {path}")


def _cmd_init(args: argparse.Namespace) -> int:
    target_dir = Path(args.dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = target_dir / DEFAULT_CONFIG_FILENAME
    env_path = target_dir / ".env.example"

    written: list[str] = []
    skipped: list[str] = []

    if cfg_path.exists() and not args.force:
        skipped.append(str(cfg_path))
    else:
        save_config(default_config(), cfg_path)
        written.append(str(cfg_path))

    if env_path.exists() and not args.force:
        skipped.append(str(env_path))
    else:
        env_path.write_text(env_template_text(), encoding="utf-8")
        written.append(str(env_path))

    print("Vibe Radar 初始化完成：")
    for p in written:
        print(f"  [已生成] {p}")
    for p in skipped:
        print(f"  [已跳过，保留原文件] {p}（如需覆盖请加 --force）")
    print("\n下一步：")
    print("  1. 拉取今日高信噪比垂直社区痛点（适合 AI Agent / 人工阅读）：vibe-radar leads --json")
    print("  2. 批量或单点 GitHub 红海查重：vibe-radar check-github \"你的点子\" --queries \"中文核心词,core english,细分词\"")
    print("  3. 终端全自动扫描（无宿主 Agent 时）：vibe-radar scan --no-llm")
    return 0


def _cmd_leads(args: argparse.Namespace, deps: CliDeps) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    cfg, _ = _resolve_config_and_env(args.config, state_dir=state_dir)
    run_day, work_date = _parse_cli_date(args.date)
    dedupe_days = cfg.radar.dedupe_days if args.days_dedupe is None else args.days_dedupe

    fetch_errors: list[dict[str, str]] = []
    if args.input_leads:
        raw_items = _load_leads_file(Path(args.input_leads))
    else:
        fetch_res = fetch_all_sources(
            cfg.sources,
            today=work_date,
            fetcher=deps.http_fetcher,
        )
        raw_items = [it.to_dict() for it in fetch_res.items]
        fetch_errors = fetch_res.errors

    ask_sources = cfg.ask_only_source_names()
    qualified, filtered_noise = filter_pain_items(
        raw_items,
        ask_only_sources=ask_sources,
        blocked_keywords=cfg.filters.blocked_keywords,
    )

    hist_file = state_dir / "opportunity_history.json"
    history_bundle = load_recent_history_bundle(
        hist_file,
        run_day,
        window_days=dedupe_days,
        include_today=True,
    )

    fresh_items: list[dict[str, Any]] = []
    all_tagged: list[dict[str, Any]] = []
    seen_count = 0
    for item in qualified:
        norm_url = normalize_source_url(str(item.get("url") or ""))
        was_seen = bool(norm_url and norm_url in history_bundle.seen_source_urls)
        if was_seen:
            seen_count += 1
        row = dict(item)
        row["seen_recently"] = was_seen
        all_tagged.append(row)
        if not was_seen:
            fresh_items.append(row)

    target_pool = all_tagged if args.include_seen else fresh_items
    ranked = rank_pain_items(
        target_pool,
        ask_only_sources=ask_sources,
        limit=max(0, int(args.limit)),
        per_source_min_quota=2,
    )

    clean_leads: list[dict[str, Any]] = []
    for item in ranked:
        entry: dict[str, Any] = {
            "source": str(item.get("source") or "unknown").strip(),
            "title": redact_text(str(item.get("title") or "").strip()),
            "summary": redact_text(strip_html(str(item.get("summary") or "")))[:260],
            "url": str(item.get("url") or "").strip(),
            "published_at": item.get("published_at"),
            "engagement": int(item.get("engagement") or 0),
        }
        if args.include_seen:
            entry["seen_recently"] = bool(item.get("seen_recently", False))
        clean_leads.append(entry)

    payload = {
        "work_date": work_date,
        "state_dir": str(state_dir),
        "fetched_count": len(raw_items),
        "filtered_noise_count": filtered_noise,
        "qualified_pain_count": len(qualified),
        "seen_within_dedupe_count": seen_count,
        "fresh_pain_count": len(fresh_items),
        "returned_count": len(clean_leads),
        "dedupe_days": dedupe_days,
        "recent_topics": list(history_bundle.recent_titles),
        "fetch_errors": fetch_errors,
        "leads": clean_leads,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"=== Vibe Radar 垂直社区痛点线索（{work_date}）===")
    print(
        f"抓取：{len(raw_items)} 条 | 过滤噪音：{filtered_noise} 条 | 合格真痛点：{len(qualified)} 条 | "
        f"{dedupe_days} 天内已推跳过：{seen_count} 条 | 本次返回：{len(clean_leads)} 条"
    )
    if fetch_errors:
        print(f"数据源降级：{len(fetch_errors)} 个（{', '.join(e.get('source', '') for e in fetch_errors)}）")
    if history_bundle.recent_titles:
        print(f"近期已推荐避重方向（{len(history_bundle.recent_titles)} 个）：{'；'.join(history_bundle.recent_titles[:5])}")
    for idx, lead in enumerate(clean_leads, start=1):
        eng_tag = f" [互动:{lead['engagement']}]" if lead["engagement"] > 0 else ""
        print(f"\n{idx}. [{lead['source']}]{eng_tag} {lead['title']}")
        print(f"   URL: {lead['url']}")
        if lead["summary"]:
            print(f"   摘要: {lead['summary'][:160]}")
    return 0


def _cmd_scan(args: argparse.Namespace, deps: CliDeps) -> int:
    state_dir = _resolve_state_dir(args.state_dir) if args.state_dir else None
    cfg, _ = _resolve_config_and_env(args.config, state_dir=state_dir)
    out_dir = Path(args.out)
    run_date = args.date or date.today().isoformat()

    fetch_errors: list[dict[str, str]] = []
    if args.input_leads:
        raw_items: list[dict[str, Any]] = _load_leads_file(Path(args.input_leads))
    else:
        fetch_res = fetch_all_sources(
            cfg.sources,
            today=run_date,
            fetcher=deps.http_fetcher,
        )
        raw_items = [it.to_dict() for it in fetch_res.items]
        fetch_errors = fetch_res.errors
        leads_snapshot = out_dir / "leads" / f"{fetch_res.run_date}.json"
        leads_snapshot.parent.mkdir(parents=True, exist_ok=True)
        leads_snapshot.write_text(
            json.dumps(fetch_res.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    llm_client = _build_llm_client(
        no_llm=args.no_llm,
        model_override=args.model,
        deps=deps,
    )
    use_llm = (not args.no_llm) and (llm_client is not None)
    if (not args.no_llm) and llm_client is None:
        print(
            "[提示] 未检测到 OPENAI_API_KEY，已自动切换为零密钥确定性规则模式（可用 .env 配置 OpenAI 兼容接口解锁动态窄场景提炼）。",
            file=sys.stderr,
        )

    hist_path = (state_dir / "opportunity_history.json") if state_dir else (out_dir / "opportunity_history.json")
    cache_path = (state_dir / "github_maturity_cache.json") if state_dir else (out_dir / "github_maturity_cache.json")
    gh_checker: GitHubMaturityChecker | None = None
    if deps.github_checker_factory is not None:
        gh_checker = deps.github_checker_factory(cache_path, cfg.github_gate, False)

    batch_judge = None
    if use_llm and llm_client is not None:
        client_ref = llm_client
        batch_judge = lambda pairs: judge_github_competitors_batch(pairs, client_ref)  # noqa: E731

    result = run_opportunity_radar(
        raw_items=raw_items,
        config=cfg,
        today=run_date,
        out_dir=out_dir,
        history_path=hist_path,
        github_cache_path=cache_path,
        dedupe_days=args.days_dedupe,
        use_llm=use_llm,
        llm_client=llm_client,
        github_checker=gh_checker,
        batch_competitor_judge=batch_judge,
        fetch_errors=fetch_errors,
    )

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0

    print(f"=== Vibe Radar 扫描完成（{result.work_date}）===")
    print(f"模式：{result.extractor_mode} | 状态：{result.status}")
    print(
        f"真痛点通过：{result.qualified_pain_count} 条 | 剔除噪音：{result.filtered_noise_count} 条 | "
        f"GitHub 红海拦截：{len(result.skipped_mature_github)} 个 | 未核验拦截：{len(result.unverified_candidates)} 个"
    )
    if result.fetch_errors:
        print(f"数据源降级：{len(result.fetch_errors)} 个（详见报告）")
    if result.extractor_error:
        print(f"LLM 提炼异常：{result.extractor_error}")
    if result.primary is not None:
        print(f"\n[今日主推] {result.primary.title}")
        print(f"  GitHub 核验：{result.primary.github_check.get('summary', '')}")
        print(f"  痛点摘要：{result.primary.pain_summary}")
        if result.backups:
            print(f"  备选方向：{len(result.backups)} 个")
    else:
        print("\n[今日结论] 暂无通过真痛点与 GitHub 蓝海门禁的主推方向（宁缺毋滥）。")
    if result.skipped_mature_github:
        print("\n[已自动拦截的红海方向]")
        for item in result.skipped_mature_github:
            repos = item.get("blocking_repos") or []
            top = f"{repos[0].get('full_name')} ({repos[0].get('stars')}★)" if repos else ""
            print(f"  - {item.get('title')} -> {top}")
    print(f"\n报告已写入：\n  Markdown: {result.markdown_path}\n  JSON:     {result.json_path}")
    return 0


def _cmd_check_github(args: argparse.Namespace, deps: CliDeps) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    cfg, _ = _resolve_config_and_env(args.config, state_dir=state_dir)
    llm_client = _build_llm_client(
        no_llm=args.no_llm,
        model_override=args.model,
        deps=deps,
    )
    queries = _split_queries(args.queries, args.query)

    if not queries:
        if llm_client is not None:
            try:
                queries = generate_search_queries_for_idea(
                    args.idea, args.pain or "", llm_client
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[错误] 自动生成检索词失败：{exc}", file=sys.stderr)
                return 2
        else:
            print(
                "[错误] 请通过 --queries \"中文核心词,core english,细分词\" 提供查重关键词（或配置 OPENAI_API_KEY 自动生成）。",
                file=sys.stderr,
            )
            return 2

    cache_path = Path(args.cache) if args.cache else (state_dir / "github_maturity_cache.json")
    competitor_judge = None
    if llm_client is not None:
        client_ref = llm_client
        competitor_judge = lambda cand, repos: judge_github_competitors(cand, repos, client_ref)  # noqa: E731

    if deps.github_checker_factory is not None:
        checker = deps.github_checker_factory(cache_path, cfg.github_gate, False)
    else:
        checker = make_github_maturity_checker(
            cache_path=cache_path,
            gate_config=cfg.github_gate,
            short_circuit=False,
        )

    verdict = check_idea_on_github(
        args.idea,
        queries,
        pain_summary=args.pain or "",
        gate_config=cfg.github_gate,
        cache_path=cache_path,
        checker=checker,
        competitor_judge=competitor_judge,
    )

    if args.json:
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
    else:
        badge = {
            "clear": "CLEAR（通过蓝海核验）",
            "mature_found": "MATURE_FOUND（已拦截：存在成熟开源项目）",
            "error": "ERROR / UNVERIFIED（核验失败，按失败闭环不建议直接开做）",
        }.get(verdict["status"], verdict["status"])
        print(f"=== GitHub 蓝海核验：{verdict['idea_title']} ===")
        print(f"结论：{badge}")
        print(f"检索词：{' | '.join(verdict['queries'])}")
        print(f"摘要：{verdict['summary']}")
        if verdict["blocking_repos"]:
            print("\n[阻断级成熟项目]")
            for r in verdict["blocking_repos"]:
                pushed = f", pushed={r['pushed_at'][:10]}" if r.get("pushed_at") else ""
                size = f", {r['size_kb']}KB" if r.get("size_kb") is not None else ""
                print(f"  - {r['full_name']} ({r['stars']}★{pushed}{size}) {r['url']}")
                if r.get("description"):
                    print(f"    {r['description']}")
        if verdict["dismissed_by_judge"]:
            print("\n[语义复核排除的非直接竞品]")
            for r in verdict["dismissed_by_judge"]:
                print(f"  - {r['full_name']} ({r['stars']}★)")
        if verdict["top_related_repos"]:
            print("\n[低星参考项目]")
            for r in verdict["top_related_repos"]:
                print(f"  - {r['full_name']} ({r['stars']}★) {r['url']}")
        if verdict.get("judge_error"):
            print(f"\n[语义复核告警] {verdict['judge_error']}（已按失败闭环保留原始拦截结果）")

    return 2 if verdict["status"] == "error" else 0


def _cmd_check_batch(args: argparse.Namespace, deps: CliDeps) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    cfg, _ = _resolve_config_and_env(args.config, state_dir=state_dir)
    run_day, _work_date = _parse_cli_date(args.date)

    try:
        raw = _read_json_input(args.file)
    except Exception as exc:  # noqa: BLE001
        print(f"[错误] 无法读取批量查重 JSON 输入：{exc}", file=sys.stderr)
        return 2

    if isinstance(raw, dict) and isinstance(raw.get("ideas"), list):
        ideas = raw["ideas"]
    elif isinstance(raw, list):
        ideas = raw
    else:
        print(
            "[错误] 输入 JSON 必须是对象数组 [...] 或 {\"ideas\": [...]}。",
            file=sys.stderr,
        )
        return 2

    ideas = [x for x in ideas if isinstance(x, dict)]
    if not ideas:
        print("[错误] 输入 JSON 中没有有效点子条目。", file=sys.stderr)
        return 2

    llm_client = _build_llm_client(
        no_llm=args.no_llm,
        model_override=args.model,
        deps=deps,
    )
    cache_path = Path(args.cache) if args.cache else (state_dir / "github_maturity_cache.json")

    if deps.github_checker_factory is not None:
        checker = deps.github_checker_factory(cache_path, cfg.github_gate, False)
    else:
        checker = make_github_maturity_checker(
            cache_path=cache_path,
            gate_config=cfg.github_gate,
            short_circuit=False,
        )

    batch_judge = None
    if llm_client is not None:
        client_ref = llm_client
        batch_judge = lambda pairs: judge_github_competitors_batch(pairs, client_ref)  # noqa: E731

    report = check_ideas_batch(
        ideas,
        run_day=run_day,
        gate_config=cfg.github_gate,
        cache_path=cache_path,
        checker=checker,
        batch_competitor_judge=batch_judge,
    )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"=== 批量 GitHub 蓝海核验（共 {report['total']} 个："
            f"CLEAR {report['clear_count']} / MATURE {report['mature_found_count']} / ERROR {report['error_count']}）==="
        )
        for item in report["results"]:
            tag = item["status"].upper()
            print(f"\n[{tag}] ({item['id']}) {item['idea_title']}")
            print(f"  检索词: {' | '.join(item['queries'])}")
            print(f"  结论: {item['summary']}")
            for r in item["blocking_repos"][:3]:
                pushed = f", pushed={r['pushed_at'][:10]}" if r.get("pushed_at") else ""
                size = f", {r['size_kb']}KB" if r.get("size_kb") is not None else ""
                print(f"    - {r['full_name']} ({r['stars']}★{pushed}{size}) [{r.get('matched_query', '')}]")

    return 2 if report["total"] > 0 and report["error_count"] == report["total"] else 0


def _cmd_history_list(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    run_day, work_date = _parse_cli_date(args.date)
    hist_file = state_dir / "opportunity_history.json"
    bundle = load_recent_history_bundle(
        hist_file,
        run_day,
        window_days=max(1, int(args.days)),
        include_today=True,
    )
    payload = {
        "work_date": work_date,
        "history_path": str(hist_file),
        "window_days": max(1, int(args.days)),
        "count": len(bundle.entries),
        "recent_titles": list(bundle.recent_titles),
        "seen_source_url_count": len(bundle.seen_source_urls),
        "entries": list(bundle.entries),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 近 {args.days} 天推荐历史（{hist_file}，共 {len(bundle.entries)} 条）===")
    if not bundle.entries:
        print("（暂无历史记录）")
        return 0
    for idx, entry in enumerate(bundle.entries, start=1):
        urls = entry.get("source_urls") or []
        print(
            f"{idx}. [{entry.get('work_date', '')}] ({entry.get('topic_key', '')}) "
            f"{entry.get('title', '')} [urls={len(urls)}]"
        )
    return 0


def _cmd_history_record(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    run_day, work_date = _parse_cli_date(args.date)
    hist_file = state_dir / "opportunity_history.json"
    retention = max(1, int(args.retention_days))

    records_to_save: list[dict[str, Any]] = []
    if args.file:
        try:
            raw = _read_json_input(args.file)
        except Exception as exc:  # noqa: BLE001
            print(f"[错误] 无法读取历史记录 JSON：{exc}", file=sys.stderr)
            return 2
        if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
            items = raw["entries"]
        elif isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict):
            items = [raw]
        else:
            print("[错误] 历史记录 JSON 格式不正确。", file=sys.stderr)
            return 2
        for entry in items:
            if not isinstance(entry, dict):
                continue
            records_to_save.append(entry)
    else:
        if not args.topic_key or not args.title:
            print(
                "[错误] 请传入 --topic-key 与 --title，或使用 --file <json> 批量写入。",
                file=sys.stderr,
            )
            return 2
        records_to_save.append(
            {
                "topic_key": args.topic_key,
                "title": args.title,
                "source_urls": list(args.source_url or ()),
                "backup_titles": list(args.backup_title or ()),
                "score": args.score,
                "mentions": max(1, len(args.source_url or ()) or 1),
            }
        )

    saved: list[dict[str, Any]] = []
    for item in records_to_save:
        topic_key = str(item.get("topic_key") or "").strip()
        title = str(item.get("title") or "").strip()
        if not topic_key or not title:
            print("[错误] 每条记录必须包含非空 topic_key 与 title。", file=sys.stderr)
            return 2
        raw_urls = item.get("source_urls") or []
        urls = [str(u).strip() for u in raw_urls if str(u).strip()] if isinstance(raw_urls, list) else []
        raw_backups = item.get("backup_titles") or []
        backups = [str(t).strip() for t in raw_backups if str(t).strip()] if isinstance(raw_backups, list) else []
        saved.append(
            record_history_entry(
                hist_file,
                run_day=run_day,
                work_date=str(item.get("work_date") or work_date),
                topic_key=topic_key,
                title=title,
                source_urls=urls,
                backup_titles=backups,
                score=int(item.get("score") or 15),
                mentions=int(item.get("mentions") or max(1, len(urls))),
                retention_days=retention,
                replace_same_day=False,
                source="agent",
            )
        )

    payload = {
        "history_path": str(hist_file),
        "recorded_count": len(saved),
        "recorded": saved,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"[已记录] 写入 {len(saved)} 条推荐历史 -> {hist_file}")
    for rec in saved:
        print(f"  - [{rec['work_date']}] {rec['topic_key']}: {rec['title']} (urls={len(rec['source_urls'])})")
    return 0


def _cmd_history_prune(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    run_day, _work_date = _parse_cli_date(args.date)
    hist_file = state_dir / "opportunity_history.json"
    kept, removed = prune_history(
        hist_file,
        run_day=run_day,
        retention_days=max(1, int(args.retention_days)),
    )
    payload = {
        "history_path": str(hist_file),
        "kept_count": kept,
        "removed_count": removed,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"[已清理] 保留 {kept} 条，清理过期记录 {removed} 条（{hist_file}）")
    return 0


def _cmd_sources_list(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    cfg, cfg_path = _resolve_config_and_env(args.config, state_dir=state_dir)
    if args.json:
        print(
            json.dumps(
                {
                    "config_path": str(cfg_path) if cfg_path else "(built-in defaults)",
                    "sources": [s.to_dict() for s in cfg.sources],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    src_label = str(cfg_path) if cfg_path else "内置默认配置"
    print(f"=== 当前监控数据源（{src_label}，共 {len(cfg.sources)} 个）===")
    for idx, src in enumerate(cfg.sources, start=1):
        flag = "ON " if src.enabled else "OFF"
        ask_tag = " [求助区]" if src.ask_only else ""
        print(f"{idx}. [{flag}] {src.name} ({src.parser}){ask_tag}")
        print(f"   URL:  {src.url}")
        if src.note:
            print(f"   说明: {src.note}")
    return 0


def _cmd_sources_add(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    if args.config:
        cfg_path = Path(args.config)
    elif args.global_config:
        cfg_path = state_dir / DEFAULT_CONFIG_FILENAME
    else:
        cfg_path = Path(DEFAULT_CONFIG_FILENAME)
    cfg = load_config(cfg_path) if cfg_path.exists() else default_config()

    new_src = SourceConfig(
        name=args.name.strip(),
        url=args.url.strip(),
        parser=args.parser.strip().lower(),
        ask_only=bool(args.ask_only),
        enabled=True,
        note=(args.note or "").strip(),
    )
    try:
        validate_source(new_src)
    except ValueError as exc:
        print(f"[拒绝添加] {exc}", file=sys.stderr)
        return 2

    existing = list(cfg.sources)
    replaced = False
    for idx, src in enumerate(existing):
        if src.name == new_src.name:
            if not args.replace:
                print(
                    f"[错误] 数据源名称 '{new_src.name}' 已存在，如需覆盖请加 --replace。",
                    file=sys.stderr,
                )
                return 2
            existing[idx] = new_src
            replaced = True
            break
    if not replaced:
        existing.append(new_src)

    updated = replace(cfg, sources=tuple(existing))
    save_config(updated, cfg_path)
    action = "已更新" if replaced else "已添加"
    print(f"[{action}] 数据源 '{new_src.name}' -> {cfg_path}")
    if _DISCOURSE_CAT_RE.search(new_src.url):
        print(
            "[提醒] 检测到 Discourse 分类链接：请务必运行 "
            f"`vibe-radar sources test --name {new_src.name} --config {cfg_path}` "
            "核实数字分类 ID 是否指向真实求助板块而非公告区。"
        )
    return 0


def _cmd_sources_test(args: argparse.Namespace, deps: CliDeps) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    cfg, _ = _resolve_config_and_env(args.config, state_dir=state_dir)
    if args.name:
        matches = [s for s in cfg.sources if s.name == args.name]
        if not matches:
            print(f"[错误] 配置中未找到数据源 '{args.name}'。", file=sys.stderr)
            return 2
        target = matches[0]
    elif args.url:
        target = SourceConfig(
            name="adhoc_test",
            url=args.url.strip(),
            parser=(args.parser or "rss").strip().lower(),
            ask_only=bool(args.ask_only),
        )
    else:
        print("[错误] 请指定 --name <源名> 或 --url <地址> 进行试抓。", file=sys.stderr)
        return 2

    try:
        validate_source(target)
        items = fetch_source(target, fetcher=deps.http_fetcher)
    except Exception as exc:  # noqa: BLE001
        print(f"[试抓失败] {exc}", file=sys.stderr)
        return 2

    ask_sources = set(cfg.ask_only_source_names())
    if target.ask_only:
        ask_sources.add(target.name.lower())

    qualified_count = 0
    preview: list[dict[str, Any]] = []
    for it in items:
        row = it.to_dict()
        is_pain = is_qualified_pain_item(
            row,
            ask_only_sources=ask_sources,
            blocked_keywords=cfg.filters.blocked_keywords,
        )
        if is_pain:
            qualified_count += 1
        if len(preview) < args.limit:
            preview.append(
                {
                    "qualified_pain": is_pain,
                    "title": it.title,
                    "url": it.url,
                    "engagement": it.engagement,
                    "summary": it.summary[:160],
                }
            )

    payload = {
        "source": target.name,
        "url": target.url,
        "parser": target.parser,
        "fetched_count": len(items),
        "qualified_pain_count": qualified_count,
        "noise_count": len(items) - qualified_count,
        "preview": preview,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 数据源试抓结果：{target.name} ({target.parser}) ===")
    print(f"URL: {target.url}")
    print(
        f"抓取总数：{len(items)} 条 | 通过真痛点门禁：{qualified_count} 条 | 判定为噪音：{len(items) - qualified_count} 条"
    )
    if preview:
        print(f"\n前 {len(preview)} 条样例预览：")
        for idx, entry in enumerate(preview, start=1):
            tag = "[PAIN ]" if entry["qualified_pain"] else "[NOISE]"
            print(f"  {idx}. {tag} {entry['title']}")
            print(f"     {entry['url']}")
    return 0


def _locate_skill_source_root() -> tuple[Path, Path | None, Path | None]:
    pkg_dir = Path(vibe_radar.__file__).resolve().parent
    # Case 1: repo layout (<root>/src/vibe_radar)
    # Case 2: exported skill layout (<root>/scripts/lib/vibe_radar)
    candidates = [
        pkg_dir.parents[1],
        pkg_dir.parents[2] if len(pkg_dir.parents) > 2 else pkg_dir.parent,
        Path.cwd(),
    ]
    skill_md: Path | None = None
    runner_py: Path | None = None
    for root in candidates:
        if skill_md is None and (root / "SKILL.md").is_file():
            skill_md = root / "SKILL.md"
        if runner_py is None and (root / "scripts" / "run.py").is_file():
            runner_py = root / "scripts" / "run.py"
    return pkg_dir, skill_md, runner_py


def _cmd_export_skill(args: argparse.Namespace) -> int:
    dest = Path(args.dest).expanduser().resolve()
    pkg_dir, skill_md, runner_py = _locate_skill_source_root()
    if skill_md is None:
        print("[错误] 未找到 SKILL.md，请在 Vibe Radar 源码目录下执行 export-skill。", file=sys.stderr)
        return 2

    target_skill_md = dest / "SKILL.md"
    if target_skill_md.exists() and not args.force:
        print(
            f"[错误] 目标目录已存在技能文件：{target_skill_md}（如需覆盖请加 --force）。",
            file=sys.stderr,
        )
        return 2

    target_scripts = dest / "scripts"
    target_lib_pkg = target_scripts / "lib" / "vibe_radar"
    target_scripts.mkdir(parents=True, exist_ok=True)

    # 覆盖导出时先清理旧的 lib/vibe_radar，防止残留旧模块
    if target_lib_pkg.exists():
        shutil.rmtree(target_lib_pkg)
    target_lib_pkg.mkdir(parents=True, exist_ok=True)

    shutil.copy2(skill_md, target_skill_md)
    target_runner = target_scripts / "run.py"
    if runner_py is not None and runner_py.resolve() != target_runner.resolve():
        shutil.copy2(runner_py, target_runner)
    else:
        target_runner.write_text(_EMBEDDED_RUNNER_SCRIPT, encoding="utf-8")

    copied_modules: list[str] = []
    for py_file in sorted(pkg_dir.glob("*.py")):
        shutil.copy2(py_file, target_lib_pkg / py_file.name)
        copied_modules.append(py_file.name)

    payload = {
        "dest": str(dest),
        "skill_md": str(target_skill_md),
        "runner": str(target_runner),
        "bundled_modules": copied_modules,
        "version": __version__,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 已导出自包含零 PATH 依赖 Skill 包（v{__version__}）===")
    print(f"目标目录：{dest}")
    print(f"  - SKILL.md:      {target_skill_md}")
    print(f"  - 启动脚本:       {target_runner}")
    print(f"  - 内置标准库模块: {len(copied_modules)} 个（零第三方依赖，无需 pip install / PATH）")
    print(f"\n验证命令：\n  python \"{target_runner}\" --version")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe-radar",
        description="Vibe Radar — 独立版蓝海微工具商机雷达（CLI + 自包含 AI Skill）",
    )
    parser.add_argument("--version", action="version", version=f"vibe-radar {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = subparsers.add_parser("init", help="初始化本地 vibe-radar.json 配置与 .env.example 模板")
    p_init.add_argument("--dir", default=".", help="目标目录（默认当前目录）")
    p_init.add_argument("--force", action="store_true", help="覆盖已存在的配置文件")

    # leads (Agent Hardware #1)
    p_leads = subparsers.add_parser(
        "leads",
        help="并发拉取垂直社区真实痛点，降噪、按互动加权排序并按 14 天历史 URL 自动避重",
    )
    p_leads.add_argument("--config", help="配置文件路径")
    p_leads.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar，用于 14 天历史避重）")
    p_leads.add_argument("--date", help="指定日期 YYYY-MM-DD（默认今日）")
    p_leads.add_argument("--days-dedupe", type=int, help="去重窗口天数（默认 14；0 表示跳过历史过滤）")
    p_leads.add_argument("--include-seen", action="store_true", help="保留近期已推 URL 并标记 seen_recently")
    p_leads.add_argument("--limit", type=int, default=25, help="返回最大痛点条数（默认 25；0 表示全部）")
    p_leads.add_argument("--input-leads", help="离线回放：从本地 JSON 线索文件读取")
    p_leads.add_argument("--json", action="store_true", help="以纯 JSON 格式输出（推荐给 AI Agent）")

    # check-github (Agent Hardware #2a)
    p_gh = subparsers.add_parser("check-github", help="针对单个产品点子执行全 3 槽 GitHub 成熟开源项目红海核验")
    p_gh.add_argument("idea", help="产品点子标题或一句话描述")
    p_gh.add_argument("--queries", help="逗号分隔的 1–3 个查重词（建议包含：中文核心品类词,英文核心词,细分场景词）")
    p_gh.add_argument("-q", "--query", action="append", help="可重复传入单个查重词")
    p_gh.add_argument("--pain", help="可选：痛点或 MVP 补充说明（供语义竞品复核参考）")
    p_gh.add_argument("--config", help="配置文件路径（用于读取成熟度阈值）")
    p_gh.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")
    p_gh.add_argument("--cache", help="GitHub 检索 7 天本地缓存文件路径（默认 <state-dir>/github_maturity_cache.json）")
    p_gh.add_argument("--no-llm", action="store_true", help="禁用外部 OpenAI 语义复核，由调用方或宿主 Agent 自行复核")
    p_gh.add_argument("--model", help="临时覆盖 OPENAI_MODEL")
    p_gh.add_argument("--json", action="store_true", help="以纯 JSON 格式输出结果")

    # check-batch (Agent Hardware #2b)
    p_batch = subparsers.add_parser(
        "check-batch",
        help="批量核验多个产品点子的 GitHub 红海程度（共享 7 天缓存与 gh 鉴权，零 403）",
    )
    p_batch.add_argument(
        "--file",
        required=True,
        help="输入 JSON 文件路径（传 - 从 stdin 读取）；格式为 [{id, title, pain?, queries: [...]}] 或 {ideas: [...]}",
    )
    p_batch.add_argument("--config", help="配置文件路径")
    p_batch.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")
    p_batch.add_argument("--cache", help="GitHub 7 天本地缓存路径（默认 <state-dir>/github_maturity_cache.json）")
    p_batch.add_argument("--date", help="指定基准日期 YYYY-MM-DD（默认今日）")
    p_batch.add_argument("--no-llm", action="store_true", help="禁用外部 OpenAI 语义复核（宿主 Agent 推荐开启）")
    p_batch.add_argument("--model", help="临时覆盖 OPENAI_MODEL")
    p_batch.add_argument("--json", action="store_true", help="以纯 JSON 格式输出")

    # history (Agent Hardware #3)
    p_hist = subparsers.add_parser("history", help="查询、写入或清理 14 天跨对话推荐记忆")
    hist_sub = p_hist.add_subparsers(dest="history_action", required=True)

    p_h_list = hist_sub.add_parser("list", help="列出近 N 天已推荐过的方向与原帖 URL")
    p_h_list.add_argument("--days", type=int, default=14, help="回看窗口天数（默认 14）")
    p_h_list.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")
    p_h_list.add_argument("--date", help="基准日期 YYYY-MM-DD（默认今日）")
    p_h_list.add_argument("--json", action="store_true", help="以纯 JSON 格式输出")

    p_h_rec = hist_sub.add_parser("record", help="记录今日最终推荐的方向与原帖 URL，供后续跨天避重")
    p_h_rec.add_argument("--topic-key", help="唯一方向英文 slug（如 raw_sidecar_renamer）")
    p_h_rec.add_argument("--title", help="推荐方向标题")
    p_h_rec.add_argument("--source-url", action="append", help="原帖 URL（可重复多次传入）")
    p_h_rec.add_argument("--backup-title", action="append", help="备选方向标题（可重复多次传入）")
    p_h_rec.add_argument("--score", type=int, default=18, help="推荐分值（默认 18）")
    p_h_rec.add_argument("--file", help="从 JSON 文件或 stdin (-) 批量写入多条记录")
    p_h_rec.add_argument("--date", help="记录日期 YYYY-MM-DD（默认今日）")
    p_h_rec.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")
    p_h_rec.add_argument("--retention-days", type=int, default=30, help="历史保留天数（默认 30）")
    p_h_rec.add_argument("--json", action="store_true", help="以纯 JSON 格式输出")

    p_h_prune = hist_sub.add_parser("prune", help="清理超过保留窗口的过期历史记录")
    p_h_prune.add_argument("--retention-days", type=int, default=30, help="保留天数（默认 30）")
    p_h_prune.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")
    p_h_prune.add_argument("--date", help="基准日期 YYYY-MM-DD（默认今日）")
    p_h_prune.add_argument("--json", action="store_true", help="以纯 JSON 格式输出")

    # scan (Standalone CLI / Cron full pipeline)
    p_scan = subparsers.add_parser("scan", help="终端全自动扫描流水线（无宿主 AI Agent 或定时任务时使用）")
    p_scan.add_argument("--config", help="配置文件路径（默认读取 ./vibe-radar.json、~/.vibe-radar/vibe-radar.json 或内置默认源）")
    p_scan.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="报告输出目录（默认 output）")
    p_scan.add_argument("--state-dir", help="可选：指定共享持久化状态目录（默认随 --out 目录）")
    p_scan.add_argument("--date", help="指定扫描日期 YYYY-MM-DD（默认今日）")
    p_scan.add_argument("--no-llm", action="store_true", help="强制使用零密钥确定性规则模式")
    p_scan.add_argument("--model", help="临时覆盖 OPENAI_MODEL")
    p_scan.add_argument("--days-dedupe", type=int, help="覆盖跨天去重窗口天数（默认 14）")
    p_scan.add_argument("--input-leads", help="离线回放：直接读取本地 JSON 线索文件跳过联网抓取")
    p_scan.add_argument("--json", action="store_true", help="以纯 JSON 格式输出结果")

    # sources
    p_src = subparsers.add_parser("sources", help="查看、添加或试抓公开合规数据源")
    src_sub = p_src.add_subparsers(dest="sources_action", required=True)

    p_src_list = src_sub.add_parser("list", help="列出当前配置的监控数据源")
    p_src_list.add_argument("--config", help="配置文件路径")
    p_src_list.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")
    p_src_list.add_argument("--json", action="store_true", help="以纯 JSON 格式输出")

    p_src_add = src_sub.add_parser("add", help="添加新的合规 RSS / Discourse / 开放 API 数据源")
    p_src_add.add_argument("--name", required=True, help="数据源唯一名称（如 my_forum_qa）")
    p_src_add.add_argument("--url", required=True, help="公开 HTTP(S) 源地址")
    p_src_add.add_argument("--parser", default="rss", choices=SUPPORTED_PARSERS, help="解析格式（默认 rss）")
    p_src_add.add_argument("--ask-only", action="store_true", help="标记为纯求助/问答专区")
    p_src_add.add_argument("--note", default="", help="备注说明")
    p_src_add.add_argument("--replace", action="store_true", help="若同名源已存在则覆盖")
    p_src_add.add_argument("--config", help="写入的目标配置文件路径（默认 ./vibe-radar.json）")
    p_src_add.add_argument("--global", dest="global_config", action="store_true", help="写入全局 ~/.vibe-radar/vibe-radar.json，跨对话持久化")
    p_src_add.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")

    p_src_test = src_sub.add_parser("test", help="试抓数据源并预览真痛点/噪音过滤效果")
    p_src_test.add_argument("--name", help="测试配置文件中已有的数据源名称")
    p_src_test.add_argument("--url", help="临时试抓任意公开合规 URL")
    p_src_test.add_argument("--parser", default="rss", choices=SUPPORTED_PARSERS, help="与 --url 配合使用的解析格式")
    p_src_test.add_argument("--ask-only", action="store_true", help="试抓时按纯求助专区规则预览")
    p_src_test.add_argument("--config", help="配置文件路径")
    p_src_test.add_argument("--state-dir", help="持久化状态目录（默认 ~/.vibe-radar）")
    p_src_test.add_argument("--limit", type=int, default=5, help="最多预览条数（默认 5）")
    p_src_test.add_argument("--json", action="store_true", help="以纯 JSON 格式输出")

    # export-skill
    p_exp = subparsers.add_parser(
        "export-skill",
        help="导出自包含、零 PATH 依赖的 Skill 目录（可直接放入 WorkBuddy / Claude Code / Codex / Antigravity）",
    )
    p_exp.add_argument("dest", help="目标技能目录（如 ~/.workbuddy/skills/vibe-radar）")
    p_exp.add_argument("--force", action="store_true", help="覆盖已存在的技能目录")
    p_exp.add_argument("--json", action="store_true", help="以纯 JSON 格式输出")

    return parser


def main(argv: Sequence[str] | None = None, *, deps: CliDeps | None = None) -> int:
    _ensure_utf8_streams()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    active_deps = deps or CliDeps()

    if args.command == "init":
        return _cmd_init(args)
    if args.command == "leads":
        return _cmd_leads(args, active_deps)
    if args.command == "scan":
        return _cmd_scan(args, active_deps)
    if args.command == "check-github":
        return _cmd_check_github(args, active_deps)
    if args.command == "check-batch":
        return _cmd_check_batch(args, active_deps)
    if args.command == "history":
        if args.history_action == "list":
            return _cmd_history_list(args)
        if args.history_action == "record":
            return _cmd_history_record(args)
        if args.history_action == "prune":
            return _cmd_history_prune(args)
    if args.command == "sources":
        if args.sources_action == "list":
            return _cmd_sources_list(args)
        if args.sources_action == "add":
            return _cmd_sources_add(args)
        if args.sources_action == "test":
            return _cmd_sources_test(args, active_deps)
    if args.command == "export-skill":
        return _cmd_export_skill(args)
    return 1
