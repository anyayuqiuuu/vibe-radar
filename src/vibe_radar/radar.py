"""商机雷达主编排器：真痛点降噪 → 动态/规则候选提炼 → 14 天跨天去重 → GitHub 蓝海拦截 → 语义复核 → 报告输出。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
import logging
from pathlib import Path
from typing import Any, Callable, Sequence

from vibe_radar.config import RadarConfig, default_config
from vibe_radar.filters import (
    PAIN_SIGNAL_WORDS,
    filter_pain_items,
    rank_pain_items,
    strip_html,
)
from vibe_radar.github_gate import (
    BatchGitHubCompetitorJudge,
    GitHubCompetitorJudge,
    GitHubMaturityChecker,
    make_github_maturity_checker,
)
from vibe_radar.history import (
    load_recent_history_bundle,
    normalize_source_url,
    record_history_entry,
)
from vibe_radar.llm import (
    OpenAICompatClient,
    extract_candidates_via_llm,
    judge_github_competitors_batch,
)
from vibe_radar.models import (
    GitHubCheckResult,
    GitHubRepoMatch,
    OpportunityBackup,
    OpportunityCandidate,
    OpportunityProposal,
    OpportunityRadarResult,
    OpportunitySourceLink,
)
from vibe_radar.privacy import redact_text

logger = logging.getLogger(__name__)

HEAT_SPIKE_SCORE_DELTA = 6
HEAT_SPIKE_MIN_MENTIONS = 3

CandidateExtractor = Callable[[list[dict[str, Any]]], list[OpportunityCandidate]]


@dataclass(frozen=True)
class _PainTheme:
    topic_key: str
    proposal_title: str
    keywords: tuple[tuple[str, int], ...]
    github_search_queries: tuple[str, ...]
    target_buyers: str
    mvp_plan: str
    monetization: str
    alternatives_and_risks: str


# 零密钥或 LLM 不可用时的确定性规则兜底归类；所有候选仍强制经过 GitHub 成熟项目拦截门禁。
_PAIN_THEMES: tuple[_PainTheme, ...] = (
    _PainTheme(
        topic_key="excel_report_automation",
        proposal_title="多表 Excel / 报表自动汇总与异常核对小工具",
        keywords=(
            ("excel", 4),
            ("报表", 4),
            ("表格", 3),
            ("对账", 4),
            ("合并", 2),
            ("汇总", 3),
            ("csv", 2),
            ("发票", 3),
            ("财务", 3),
        ),
        github_search_queries=(
            "excel 合并 汇总",
            "excel merge",
            "多表 对账",
        ),
        target_buyers="中小门店老板、财务/行政/运营上班族；每周手工合并多张表极易出错，愿意为省心工具付费。",
        mvp_plan="1–2 天用 Python 或本地网页做「拖入多个表 → 原表只读 → 一键汇总 + 缺项/异常单列导出」桌面小工具。",
        monetization="单机买断 + 按门店/部门表格模板微调的轻量定制。",
        alternatives_and_risks="已有替代品：Excel PowerQuery / WPS 宏，但小白门槛高；避坑：绝不修改用户原表，先做脱敏示例演示。",
    ),
    _PainTheme(
        topic_key="pdf_doc_batch_tool",
        proposal_title="PDF / Word / 扫描件批量提取与排版清洗工具",
        keywords=(
            ("pdf", 4),
            ("word", 3),
            ("文档", 3),
            ("ocr", 4),
            ("扫描", 3),
            ("合同", 3),
            ("简历", 3),
            ("转换", 2),
            ("压缩", 2),
            ("水印", 3),
        ),
        github_search_queries=(
            "pdf 批量",
            "pdf batch",
            "pdf 提取 水印",
        ),
        target_buyers="行政、人事、法务、销售及个体商户；高频处理合同/报价单/资料包，怕把涉密文件传到陌生在线网站。",
        mvp_plan="1–2 天做纯本地离线工具：拖放文件夹即可批量拆分、合并、提文字、按规则重命名并导出清单。",
        monetization="「本地离线不泄密」为核心卖点，适合单机买断 + 垂直行业模板定制。",
        alternatives_and_risks="已有替代品：Stirling-PDF 等自托管工具；避坑：避开复杂版式完美还原承诺，聚焦垂直模板场景。",
    ),
    _PainTheme(
        topic_key="knowledge_notes_workflow",
        proposal_title="碎片资料 / 笔记自动归档与 AI 提炼插件（Skill）",
        keywords=(
            ("obsidian", 4),
            ("notion", 4),
            ("笔记", 3),
            ("知识库", 4),
            ("剪藏", 3),
            ("收藏", 2),
            ("markdown", 3),
            ("归档", 3),
            ("飞书", 3),
        ),
        github_search_queries=(
            "obsidian 归档",
            "obsidian plugin",
            "markdown clipper",
        ),
        target_buyers="重度内容工作者、自媒体、研究者与效率控；收藏吃灰严重，愿意为一键自动分类+摘要的工作流付费。",
        mvp_plan="1–2 天打包成 Obsidian 插件或 AI Skill，支持按规则自动打标签、去重并生成周报摘要。",
        monetization="模板/Skill 买断包 + 个人/小团队知识库搭建轻量定制。",
        alternatives_and_risks="已有替代品：各类开源剪藏插件；避坑：做到 3 分钟开箱即用，不要让用户手写正则或复杂配置。",
    ),
    _PainTheme(
        topic_key="batch_file_media_cleaner",
        proposal_title="本地文件 / 图片 / 音视频批量重命名与归类工具",
        keywords=(
            ("批量", 4),
            ("重命名", 4),
            ("文件夹", 3),
            ("去重", 3),
            ("截图", 3),
            ("字幕", 3),
            ("音频", 3),
        ),
        github_search_queries=(
            "批量重命名",
            "batch rename",
            "file organizer",
        ),
        target_buyers="电商运营、剪辑/设计助理与小老板；每天面对几百个杂乱素材文件，手工整理耗时极长。",
        mvp_plan="1–2 天做成可视化本地工具：预览重命名/归类结果后再执行，支持一键撤销。",
        monetization="低价引流买断工具 + 按团队素材规范定制脚本。",
        alternatives_and_risks="已有替代品：OncePower / PowerToys / Bulk Rename Utility；避坑：必须提供模拟预览 + 一键回滚。",
    ),
    _PainTheme(
        topic_key="ai_workflow_assistant",
        proposal_title="面向特定岗位的 AI 自动化 Skill / 轻量助手",
        keywords=(
            ("agent", 3),
            ("skill", 4),
            ("提示词", 3),
            ("prompt", 3),
            ("自动化", 4),
            ("工作流", 4),
            ("脚本", 3),
            ("报告", 3),
        ),
        github_search_queries=(
            "报告 生成",
            "report generator",
            "ai workflow",
        ),
        target_buyers="想用 AI 提效但不会写代码、不会配环境的上班族与小团队；愿意为开箱即用的场景化方案买单。",
        mvp_plan="1–3 天围绕单一高频任务（如部门模板报告填充、周报汇总）做一键运行的小工具或 Skill 包。",
        monetization="场景工具买断 + 帮客户接入自家资料/流程的轻量定制。",
        alternatives_and_risks="已有替代品：通用大模型网页；避坑：紧扣「输入固定资料 → 一键出成品」，不做空泛聊天壳。",
    ),
)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _parse_work_date(today: date | str | None) -> tuple[date, str]:
    if isinstance(today, date):
        return today, today.isoformat()
    if isinstance(today, str) and today.strip():
        text = today.strip()
        return date.fromisoformat(text[:10]), text
    now_day = date.today()
    return now_day, now_day.isoformat()


def _save_history_entry(
    history_path: Path,
    run_day: date,
    work_date: str,
    primary: OpportunityProposal | None,
    backups: Sequence[OpportunityBackup] = (),
    *,
    retention_days: int = 30,
) -> None:
    if primary is None:
        return
    source_urls = [link.url for link in primary.source_links if link.url]
    backup_titles: list[str] = []
    for b in backups:
        if b.title:
            backup_titles.append(b.title)
        if b.source_url:
            source_urls.append(b.source_url)
    record_history_entry(
        history_path,
        run_day=run_day,
        work_date=work_date,
        topic_key=primary.topic_key,
        title=primary.title,
        source_urls=source_urls,
        backup_titles=backup_titles,
        score=primary.score,
        mentions=primary.mentions,
        retention_days=retention_days,
        replace_same_day=True,
        source="scan",
    )


def _score_item_against_theme(item: dict[str, Any], theme: _PainTheme) -> int:
    title = str(item.get("title") or "")
    summary = strip_html(str(item.get("summary") or ""))[:400]
    haystack = f"{title}\n{summary}".lower()

    theme_score = 0
    for kw, weight in theme.keywords:
        if kw in haystack:
            theme_score += weight
    if theme_score == 0:
        return 0

    signal_bonus = 0
    for kw, weight in PAIN_SIGNAL_WORDS:
        if kw in haystack:
            signal_bonus += weight
    if signal_bonus == 0:
        return 0
    return theme_score + min(signal_bonus, 6)


def extract_rule_candidates(
    qualified_items: list[dict[str, Any]],
) -> list[OpportunityCandidate]:
    """零密钥规则兜底提炼器：在通过真痛点门禁的帖子上按主题聚类生成候选。"""
    candidates: list[OpportunityCandidate] = []
    for theme in _PAIN_THEMES:
        matched: list[tuple[int, dict[str, Any]]] = []
        seen_urls: set[str] = set()
        for item in qualified_items:
            url = str(item.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            sc = _score_item_against_theme(item, theme)
            if sc > 0:
                seen_urls.add(url)
                matched.append((sc, item))
        if not matched:
            continue
        matched.sort(key=lambda pair: pair[0], reverse=True)
        total_score = matched[0][0] + min((len(matched) - 1) * 2, 8)
        top_links = [
            OpportunitySourceLink(
                source=str(item.get("source") or "unknown").strip(),
                title=redact_text(str(item.get("title") or "").strip()),
                url=str(item.get("url") or "").strip(),
            )
            for _, item in matched[:3]
        ]
        sample_titles = "；".join(link.title for link in top_links[:2])
        pain_summary = redact_text(
            f"当日在公开社区观察到 {len(matched)} 条真实求助，典型问题包括：{sample_titles}。"
        )
        candidates.append(
            OpportunityCandidate(
                topic_key=theme.topic_key,
                title=theme.proposal_title,
                pain_summary=pain_summary,
                source_links=top_links,
                target_buyers=theme.target_buyers,
                mvp_plan=theme.mvp_plan,
                monetization=theme.monetization,
                alternatives_and_risks=theme.alternatives_and_risks,
                github_search_queries=list(theme.github_search_queries),
                score=total_score,
                mentions=len(matched),
            )
        )
    candidates.sort(key=lambda c: (c.score, c.mentions), reverse=True)
    return candidates


def format_radar_markdown(result: OpportunityRadarResult) -> str:
    mode_label = {
        "llm": "LLM 动态窄场景提炼 + 批量语义竞品复核",
        "llm_failed": "LLM 提炼异常（已按宁缺毋滥原则暂停降级模板）",
        "rule": "零密钥确定性规则模式（--no-llm）",
        "custom": "自定义提炼器",
    }.get(result.extractor_mode, result.extractor_mode)

    lines: list[str] = [
        f"# Vibe Radar · 每日蓝海商机雷达（{result.work_date}）",
        "",
        f"- **运行模式**：{mode_label}",
        f"- **痛点筛查**：通过真实求助门禁 **{result.qualified_pain_count}** 条，自动剔除公告/招聘/自荐/闲聊噪音 **{result.filtered_noise_count}** 条",
        f"- **GitHub 蓝海拦截**：已拦截已有成熟开源项目的方向 **{len(result.skipped_mature_github)}** 个",
    ]
    if result.fetch_errors:
        failed_names = ", ".join(e.get("source", "unknown") for e in result.fetch_errors)
        lines.append(f"- **数据源降级告警**：{len(result.fetch_errors)} 个源拉取失败（{failed_names}）")
    lines.append("")

    if result.primary is None:
        if result.extractor_error:
            safe_err = " ".join(result.extractor_error.replace("`", "'").split())
            lines.append(
                f"⚠️ 今日商机提炼模型调用异常（`{safe_err}`），已按宁缺毋滥原则暂停输出降级模板提案。"
            )
            if result.reference_pain_links:
                lines.append("")
                lines.append("## 当日高相关原始求助参考")
                lines.append("")
                for ref in result.reference_pain_links:
                    lines.append(
                        f"- [{ref.get('source', '')}] {ref.get('title', '')}（{ref.get('url', '')}）"
                    )
        elif result.skipped_mature_github:
            lines.append("今日候选方向在 GitHub 上均已有成熟开源项目，已按规则全部拦截，暂无蓝海商机推荐。")
        elif result.unverified_candidates:
            lines.append("今日 GitHub 查重接口异常，按失败闭环（Fail-Closed）规则未放行未经核验的商机提案。")
        else:
            lines.append("今日公开社区未发现满足真痛点与蓝海门槛的商机提案。")
        lines.append("")
    else:
        p = result.primary
        spike_note = "（🔥 热度明显飙升，突破跨天去重）" if p.heat_spike else ""
        gh_summary = str((p.github_check or {}).get("summary") or "已通过 GitHub 成熟度核验")
        lines.extend(
            [
                f"## 今日主推：{p.title}{spike_note}",
                "",
                f"- **痛点归类**：`{p.topic_key}`（关联真实求助 {p.mentions} 条，可行性分：{p.score}）",
                f"- **GitHub 查重结论**：{gh_summary}",
                f"- **痛点来源与归纳**：{p.pain_summary}",
                f"- **目标买家与付费理由**：{p.target_buyers}",
                f"- **1–3 天 MVP 方案**：{p.mvp_plan}",
                f"- **卖点与变现切入**：{p.monetization}",
                f"- **已有替代品与避坑提醒**：{p.alternatives_and_risks}",
            ]
        )
        if p.source_links:
            lines.append("- **原帖溯源**：")
            for link in p.source_links:
                lines.append(f"  - [{link.source}] {link.title}（{link.url}）")
        lines.append("")

        if result.backups:
            lines.append("## 备选方向（一句话）")
            lines.append("")
            for idx, b in enumerate(result.backups, start=1):
                url_part = f"（{b.source_url}）" if b.source_url else ""
                gh_note = f" [{b.github_check_summary}]" if b.github_check_summary else ""
                lines.append(f"{idx}. **{b.title}**：{b.one_liner}{gh_note}{url_part}")
            lines.append("")

    if result.skipped_mature_github:
        lines.append("## 已自动拦截（GitHub 已有成熟开源项目）")
        lines.append("")
        for item in result.skipped_mature_github:
            repos = item.get("blocking_repos") or []
            repo_desc = "、".join(
                f"{r.get('full_name', '')} ({r.get('stars', 0)}★)"
                for r in repos[:2]
                if isinstance(r, dict)
            )
            lines.append(f"- ~~{item.get('title', '')}~~ → 已有成熟项目：{repo_desc}")
        lines.append("")

    if result.unverified_candidates:
        lines.append("## 未放行候选（GitHub 查重失败）")
        lines.append("")
        for item in result.unverified_candidates:
            lines.append(f"- {item.get('title', '')}（原因：{item.get('error', '检索异常')}）")
        lines.append("")

    if result.skipped_recent_topics:
        lines.append(
            f"> 已按跨天去重窗口自动跳过近期推过的同类方向：{', '.join(result.skipped_recent_topics)}"
        )
        lines.append("")

    return "\n".join(lines)


def run_opportunity_radar(
    *,
    raw_items: Sequence[Any],
    config: RadarConfig | None = None,
    today: date | str | None = None,
    out_dir: Path = Path("output"),
    history_path: Path | None = None,
    github_cache_path: Path | None = None,
    dedupe_days: int | None = None,
    use_llm: bool = True,
    llm_client: OpenAICompatClient | None = None,
    candidate_extractor: CandidateExtractor | None = None,
    github_checker: GitHubMaturityChecker | None = None,
    competitor_judge: GitHubCompetitorJudge | None = None,
    batch_competitor_judge: BatchGitHubCompetitorJudge | None = None,
    fetch_errors: list[dict[str, str]] | None = None,
) -> OpportunityRadarResult:
    """执行完整商机雷达：强降噪真痛点筛查 → 14 天 URL 避重 → 候选提炼 → 全 3 槽 GitHub 蓝海拦截 → 批量语义复核 → 落盘报告。"""
    cfg = config or default_config()
    run_day, work_date = _parse_work_date(today)
    eff_dedupe_days = cfg.radar.dedupe_days if dedupe_days is None else dedupe_days
    hist_file = history_path or (out_dir / "opportunity_history.json")
    cache_file = github_cache_path or (out_dir / "github_maturity_cache.json")

    ask_sources = cfg.ask_only_source_names()
    qualified_items, filtered_noise_count = filter_pain_items(
        raw_items,
        ask_only_sources=ask_sources,
        blocked_keywords=cfg.filters.blocked_keywords,
    )
    history_bundle = load_recent_history_bundle(
        hist_file,
        run_day,
        window_days=eff_dedupe_days,
        include_today=False,
    )
    recent_history = history_bundle.topic_scores
    fresh_qualified_items = [
        item
        for item in qualified_items
        if normalize_source_url(str(item.get("url") or "")) not in history_bundle.seen_source_urls
    ]

    extractor_mode = "rule"
    extractor_error: str | None = None
    reference_pain_links: list[dict[str, str]] = []
    candidates: list[OpportunityCandidate] = []

    if fresh_qualified_items:
        if candidate_extractor is not None:
            extractor_mode = "custom"
            candidates = candidate_extractor(fresh_qualified_items)
        elif use_llm and llm_client is not None:
            try:
                candidates = extract_candidates_via_llm(
                    fresh_qualified_items,
                    llm_client,
                    ask_only_sources=ask_sources,
                    avoid_topics=history_bundle.recent_titles,
                )
                extractor_mode = "llm"
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "LLM extractor failed after retries (%s); refusing silent rule-template fallback",
                    exc,
                )
                extractor_mode = "llm_failed"
                extractor_error = " ".join(redact_text(str(exc)).replace("`", "'").split())[:300]
                ranked_refs = rank_pain_items(
                    fresh_qualified_items,
                    ask_only_sources=ask_sources,
                    limit=5,
                )
                reference_pain_links = [
                    {
                        "source": str(it.get("source") or "unknown").strip(),
                        "title": redact_text(str(it.get("title") or "").strip()),
                        "url": str(it.get("url") or "").strip(),
                    }
                    for it in ranked_refs
                    if str(it.get("url") or "").strip()
                ]
        else:
            candidates = extract_rule_candidates(fresh_qualified_items)
            extractor_mode = "rule"

    candidates = sorted(candidates, key=lambda c: (c.score, c.mentions), reverse=True)
    checker = github_checker or make_github_maturity_checker(
        cache_path=cache_file,
        gate_config=cfg.github_gate,
        short_circuit=False,
    )

    primary: OpportunityProposal | None = None
    backups: list[OpportunityBackup] = []
    skipped_recent: list[str] = []
    if qualified_items and not fresh_qualified_items:
        skipped_recent.append("all_sources_seen_within_14d")
    skipped_mature_github: list[dict[str, Any]] = []
    unverified_candidates: list[dict[str, Any]] = []

    # Phase 1: 跨天去重 + 全量 3 槽 GitHub 查重
    checked_entries: list[tuple[OpportunityCandidate, bool, GitHubCheckResult]] = []
    for cand in candidates:
        prev_score = recent_history.get(cand.topic_key)
        heat_spike = False
        if prev_score is not None:
            is_spike = (
                cand.score >= prev_score + HEAT_SPIKE_SCORE_DELTA
                or cand.mentions >= HEAT_SPIKE_MIN_MENTIONS
            )
            if not is_spike:
                skipped_recent.append(cand.topic_key)
                continue
            heat_spike = True
        elif cand.source_links and all(
            normalize_source_url(link.url) in history_bundle.seen_source_urls
            for link in cand.source_links
        ):
            skipped_recent.append(cand.topic_key)
            continue

        gh_check = checker(cand.github_search_queries, run_day)
        checked_entries.append((cand, heat_spike, gh_check))

    # Phase 2: 批量语义竞品复核（异常时严格失败闭环）
    mature_entries = [
        (cand, gh_check.blocking_repos)
        for cand, _spike, gh_check in checked_entries
        if gh_check.status == "mature_found"
    ]
    judged_blocking_by_key: dict[str, list[GitHubRepoMatch]] = {}
    if mature_entries:
        if batch_competitor_judge is not None:
            try:
                judged_blocking_by_key = batch_competitor_judge(mature_entries)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Batch competitor judge failed (%s); keeping raw blocking repos", exc)
                judged_blocking_by_key = {
                    cand.topic_key: list(repos) for cand, repos in mature_entries
                }
        elif competitor_judge is not None:
            for cand, repos in mature_entries:
                try:
                    judged_blocking_by_key[cand.topic_key] = competitor_judge(cand, repos)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Competitor judge failed for %s (%s); keeping raw blocking repos",
                        cand.topic_key,
                        exc,
                    )
                    judged_blocking_by_key[cand.topic_key] = list(repos)
        elif use_llm and llm_client is not None and github_checker is None:
            try:
                judged_blocking_by_key = judge_github_competitors_batch(
                    mature_entries, llm_client
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("LLM batch competitor judge failed (%s); keeping raw blocking repos", exc)
                judged_blocking_by_key = {
                    cand.topic_key: list(repos) for cand, repos in mature_entries
                }
        else:
            judged_blocking_by_key = {
                cand.topic_key: list(repos) for cand, repos in mature_entries
            }

    # Phase 3: 结合复核结果与 Fail-Closed 门禁产出主推与备选
    for cand, heat_spike, gh_check in checked_entries:
        if primary is not None and len(backups) >= cfg.radar.max_backups:
            break

        if gh_check.status == "mature_found":
            confirmed_blocking = judged_blocking_by_key.get(
                cand.topic_key, gh_check.blocking_repos
            )
            if confirmed_blocking:
                skipped_mature_github.append(
                    {
                        "topic_key": cand.topic_key,
                        "title": cand.title,
                        "queries": gh_check.queries,
                        "blocking_repos": [r.to_dict() for r in confirmed_blocking],
                    }
                )
                continue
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

        if gh_check.status != "clear":
            unverified_candidates.append(
                {
                    "topic_key": cand.topic_key,
                    "title": cand.title,
                    "queries": gh_check.queries,
                    "error": gh_check.error or "github_check_error",
                }
            )
            continue

        gh_payload = {
            **gh_check.to_dict(),
            "summary": gh_check.format_summary(),
        }
        if primary is None:
            primary = OpportunityProposal(
                title=cand.title,
                topic_key=cand.topic_key,
                pain_summary=cand.pain_summary,
                source_links=cand.source_links[:3],
                target_buyers=cand.target_buyers,
                mvp_plan=cand.mvp_plan,
                monetization=cand.monetization,
                alternatives_and_risks=cand.alternatives_and_risks,
                score=cand.score,
                mentions=cand.mentions,
                heat_spike=heat_spike,
                github_check=gh_payload,
            )
        elif len(backups) < cfg.radar.max_backups:
            lead_link = cand.source_links[0] if cand.source_links else None
            backups.append(
                OpportunityBackup(
                    title=cand.title,
                    topic_key=cand.topic_key,
                    one_liner=redact_text(
                        f"源自真实求助（如「{lead_link.title}」），{cand.mvp_plan}"
                        if lead_link
                        else cand.mvp_plan
                    ),
                    source_url=lead_link.url if lead_link else "",
                    score=cand.score,
                    github_check_summary=gh_check.format_summary(),
                )
            )

    day_out = out_dir / work_date
    json_path = day_out / "opportunity_radar.json"
    md_path = day_out / "opportunity_radar.md"

    result = OpportunityRadarResult(
        status="degraded" if extractor_mode == "llm_failed" else "completed",
        work_date=work_date,
        primary=primary,
        backups=backups,
        skipped_recent_topics=skipped_recent,
        skipped_mature_github=skipped_mature_github,
        unverified_candidates=unverified_candidates,
        fetch_errors=list(fetch_errors or []),
        filtered_noise_count=filtered_noise_count,
        qualified_pain_count=len(qualified_items),
        extractor_mode=extractor_mode,
        extractor_error=extractor_error,
        reference_pain_links=reference_pain_links,
        json_path=str(json_path),
        markdown_path=str(md_path),
    )
    _atomic_write_json(json_path, result.to_dict())
    _atomic_write_text(md_path, format_radar_markdown(result))
    _save_history_entry(
        hist_file,
        run_day,
        work_date,
        primary,
        backups,
        retention_days=cfg.radar.history_retention_days,
    )
    return result
