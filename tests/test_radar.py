"""端到端商机雷达编排测试（100% 离线）：规则兜底、14 天去重、热度飙升、红海拦截、语义复核与失败闭环。"""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from vibe_radar.llm import LLMConfig, OpenAICompatClient
from vibe_radar.models import (
    GitHubCheckResult,
    GitHubRepoMatch,
    OpportunityCandidate,
    OpportunitySourceLink,
)
from vibe_radar.radar import run_opportunity_radar


def _always_clear(queries: list[str], _run_day: date) -> GitHubCheckResult:
    return GitHubCheckResult(
        status="clear",
        queries=list(queries),
        checked_at="2026-12-23T00:00:00+00:00",
    )


def test_radar_rule_mode_produces_primary_backups_and_sanitized_report(tmp_path: Path) -> None:
    raw_items = [
        {
            "source": "v2ex_qna",
            "title": "求助：每周手工合并 20 张门店 Excel 报表对账太痛苦了",
            "summary": "有没有本地小工具可以自动汇总 Excel 表格并标出异常？",
            "url": "https://www.v2ex.com/t/1001",
        },
        {
            "source": "appinn_ask_rss",
            "title": "求推荐本地离线 PDF 合同批量提取文字与加水印工具",
            "summary": "不想上传在线网站，怕涉密",
            "url": "https://meta.appinn.net/t/2001",
        },
        {
            "source": "obsidian_zh_ask",
            "title": "Obsidian 笔记怎么自动归档剪藏并生成周报摘要？",
            "summary": "收藏了很多 markdown 资料吃灰",
            "url": "https://forum-zh.obsidian.md/t/3001",
        },
        {
            "source": "obsidian_zh_ask",
            "title": "Insider 版本 v1.16.0 开始测试",
            "summary": "发布说明",
            "url": "https://forum-zh.obsidian.md/t/9999",
        },
    ]

    result = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-23",
        out_dir=tmp_path / "output",
        use_llm=False,
        github_checker=_always_clear,
    )

    assert result.extractor_mode == "rule"
    assert result.qualified_pain_count == 3
    assert result.filtered_noise_count == 1
    assert result.primary is not None
    assert result.primary.topic_key == "excel_report_automation"
    assert len(result.backups) == 2

    md_path = Path(result.markdown_path)
    json_path = Path(result.json_path)
    assert md_path.exists()
    assert json_path.exists()
    md_text = md_path.read_text(encoding="utf-8")
    assert "Vibe Radar" in md_text
    assert "GitHub 查重结论" in md_text
    assert (tmp_path / "output" / "opportunity_history.json").exists()


def test_radar_dedupes_within_14_days_and_allows_heat_spike(tmp_path: Path) -> None:
    out_dir = tmp_path / "output"
    out_dir.mkdir(parents=True)
    (out_dir / "opportunity_history.json").write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "work_date": "2026-12-20",
                        "topic_key": "excel_report_automation",
                        "title": "多表 Excel / 报表自动汇总与异常核对小工具",
                        "score": 14,
                        "mentions": 1,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 普通热度：跳过 excel，主推 pdf
    res1 = run_opportunity_radar(
        raw_items=[
            {
                "source": "v2ex_qna",
                "title": "求助：Excel 报表合并",
                "summary": "手工合并麻烦",
                "url": "https://www.v2ex.com/t/1002",
            },
            {
                "source": "appinn_ask_rss",
                "title": "求推荐本地离线 PDF 合同批量提取与清洗工具",
                "summary": "扫描件 OCR 整理",
                "url": "https://meta.appinn.net/t/2002",
            },
        ],
        today="2026-12-23",
        out_dir=out_dir,
        use_llm=False,
        github_checker=_always_clear,
    )
    assert res1.primary is not None
    assert res1.primary.topic_key == "pdf_doc_batch_tool"
    assert "excel_report_automation" in res1.skipped_recent_topics

    # 热度飙升（>=3条讨论）：突破去重并标记 heat_spike
    res2 = run_opportunity_radar(
        raw_items=[
            {
                "source": "v2ex_qna",
                "title": "求助：Excel 报表自动对账工具",
                "summary": "财务每月汇总表格",
                "url": "https://www.v2ex.com/t/1010",
            },
            {
                "source": "appinn_ask_rss",
                "title": "求推荐多表 Excel 合并汇总软件",
                "summary": "发票和报表核对",
                "url": "https://meta.appinn.net/t/1011",
            },
            {
                "source": "v2ex_ideas",
                "title": "有没有自动汇总门店 Excel 表格的小工具",
                "summary": "手动复制粘贴太慢",
                "url": "https://www.v2ex.com/t/1012",
            },
        ],
        today="2026-12-24",
        out_dir=out_dir,
        use_llm=False,
        github_checker=_always_clear,
    )
    assert res2.primary is not None
    assert res2.primary.topic_key == "excel_report_automation"
    assert res2.primary.heat_spike is True


def test_radar_blocks_mature_github_and_fails_closed_on_error(tmp_path: Path) -> None:
    raw_items = [
        {
            "source": "appinn_ask_rss",
            "title": "求助：批量重命名图片和文件夹的本地工具推荐",
            "summary": "每天手工整理几百张素材太慢",
            "url": "https://meta.appinn.net/t/5001",
        },
        {
            "source": "appinn_ask_rss",
            "title": "StartAllBack 下任务栏图标顺序重启后错乱，有办法固定吗？",
            "summary": "重启资源管理器就乱序",
            "url": "https://meta.appinn.net/t/5002",
        },
    ]

    def extractor(_items: list[dict]) -> list[OpportunityCandidate]:
        return [
            OpportunityCandidate(
                topic_key="batch_rename",
                title="批量重命名百宝箱",
                pain_summary="批量重命名图片",
                source_links=[OpportunitySourceLink("appinn_ask_rss", "批量重命名", "https://meta.appinn.net/t/5001")],
                target_buyers="素材运营",
                mvp_plan="桌面重命名工具",
                monetization="买断",
                alternatives_and_risks="需回滚",
                github_search_queries=["batch rename gui", "批量重命名"],
                score=28,
            ),
            OpportunityCandidate(
                topic_key="taskbar_order",
                title="StartAllBack 任务栏图标顺序快照锁定器",
                pain_summary="explorer 重启后任务栏图标乱序",
                source_links=[OpportunitySourceLink("appinn_ask_rss", "任务栏乱序", "https://meta.appinn.net/t/5002")],
                target_buyers="Win11 桌面用户",
                mvp_plan="保存并恢复任务栏图标布局",
                monetization="轻量买断",
                alternatives_and_risks="只读配置",
                github_search_queries=["StartAllBack taskbar order", "任务栏 图标 顺序"],
                score=22,
            ),
        ]

    def mixed_checker(queries: list[str], _d: date) -> GitHubCheckResult:
        if any("rename" in q.lower() for q in queries):
            return GitHubCheckResult(
                status="mature_found",
                queries=queries,
                blocking_repos=[
                    GitHubRepoMatch("ilgnefz/once_power", 1137, "https://github.com/ilgnefz/once_power")
                ],
            )
        return GitHubCheckResult(status="clear", queries=queries)

    res = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-23",
        out_dir=tmp_path / "out1",
        candidate_extractor=extractor,
        github_checker=mixed_checker,
    )
    assert res.primary is not None
    assert res.primary.topic_key == "taskbar_order"
    assert len(res.skipped_mature_github) == 1
    assert res.skipped_mature_github[0]["blocking_repos"][0]["full_name"] == "ilgnefz/once_power"

    # GitHub 报错时严格 fail-closed：primary=None，记入 unverified_candidates
    res_err = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-23",
        out_dir=tmp_path / "out2",
        candidate_extractor=extractor,
        github_checker=lambda qs, _d: GitHubCheckResult(status="error", queries=qs, error="HTTP 403"),
    )
    assert res_err.primary is None
    assert len(res_err.unverified_candidates) == 2


def test_radar_semantic_judge_clears_collision_and_fails_closed_on_exception(tmp_path: Path) -> None:
    raw_items = [
        {
            "source": "appinn_ask_rss",
            "title": "StartAllBack 下任务栏图标顺序重启后错乱，有办法固定吗？",
            "summary": "每次重启 explorer 图标顺序全乱",
            "url": "https://meta.appinn.net/t/5002",
        }
    ]
    cand = OpportunityCandidate(
        topic_key="taskbar_order_locker",
        title="Win11 任务栏图标顺序锁定器",
        pain_summary="重启资源管理器后任务栏图标乱序。",
        source_links=[OpportunitySourceLink("appinn_ask_rss", "任务栏乱序", "https://meta.appinn.net/t/5002")],
        target_buyers="Win11 用户",
        mvp_plan="快照并自动恢复任务栏图标顺序",
        monetization="买断",
        alternatives_and_risks="只读配置",
        github_search_queries=["任务栏 图标", "taskbar icon order"],
        score=24,
    )

    def collision_checker(queries: list[str], _d: date) -> GitHubCheckResult:
        return GitHubCheckResult(
            status="mature_found",
            queries=queries,
            blocking_repos=[
                GitHubRepoMatch(
                    full_name="Ferris-echo/FerrisPulse",
                    stars=270,
                    url="https://github.com/Ferris-echo/FerrisPulse",
                    description="外设任务栏电量监控",
                )
            ],
        )

    res_cleared = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-23",
        out_dir=tmp_path / "out_clear",
        candidate_extractor=lambda _items: [cand],
        github_checker=collision_checker,
        competitor_judge=lambda _c, _repos: [],
    )
    assert res_cleared.primary is not None
    assert res_cleared.skipped_mature_github == []

    def failing_judge(_c, _repos):
        raise RuntimeError("judge api error")

    res_fail_closed = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-23",
        out_dir=tmp_path / "out_fail",
        candidate_extractor=lambda _items: [cand],
        github_checker=collision_checker,
        competitor_judge=failing_judge,
    )
    assert res_fail_closed.primary is None
    assert len(res_fail_closed.skipped_mature_github) == 1


def test_radar_dedupes_by_source_urls_and_refuses_silent_rule_fallback_on_llm_failure(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "out_url_dedupe"
    raw_items = [
        {
            "source": "appinn_ask_rss",
            "title": "求推荐本地离线 PDF 合同批量提取文字与加水印工具",
            "summary": "不想上传在线网站，怕涉密",
            "url": "https://meta.appinn.net/t/2001",
        }
    ]
    # Day 1 推荐并写入 source_urls
    res_day1 = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-23",
        out_dir=out_dir,
        use_llm=False,
        github_checker=_always_clear,
    )
    assert res_day1.primary is not None

    # Day 2 同一条原帖 URL 再次出现，即便换自定义提炼器起不同 topic_key 也会被前置 URL 避重过滤
    res_day2 = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-24",
        out_dir=out_dir,
        use_llm=False,
        github_checker=_always_clear,
    )
    assert res_day2.primary is None
    assert "all_sources_seen_within_14d" in res_day2.skipped_recent_topics

    # LLM 模式失败时绝不静默降级为 5 桶规则模板，必须诚实标记 degraded + reference_pain_links
    def broken_post(_u: str, _h: dict[str, str], _b: bytes, _t: float) -> bytes:
        raise RuntimeError("upstream 503 overloaded")

    broken_client = OpenAICompatClient(LLMConfig(api_key="sk-test"), http_post=broken_post)
    res_degraded = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-24",
        out_dir=tmp_path / "out_degraded",
        use_llm=True,
        llm_client=broken_client,
        github_checker=_always_clear,
    )
    assert res_degraded.status == "degraded"
    assert res_degraded.extractor_mode == "llm_failed"
    assert res_degraded.primary is None
    assert res_degraded.extractor_error and "503" in res_degraded.extractor_error
    assert len(res_degraded.reference_pain_links) == 1
    md_text = Path(res_degraded.markdown_path).read_text(encoding="utf-8")
    assert "暂停输出降级模板提案" in md_text


def test_radar_fails_closed_when_judge_dismisses_collision_but_other_slot_errored(
    tmp_path: Path,
) -> None:
    raw_items = [
        {
            "source": "appinn_ask_rss",
            "title": "StartAllBack 下任务栏图标顺序重启后错乱，有办法固定吗？",
            "summary": "每次重启 explorer 图标顺序全乱",
            "url": "https://meta.appinn.net/t/5002",
        }
    ]
    cand = OpportunityCandidate(
        topic_key="taskbar_order_locker",
        title="Win11 任务栏图标顺序锁定器",
        pain_summary="重启资源管理器后任务栏图标乱序。",
        source_links=[OpportunitySourceLink("appinn_ask_rss", "任务栏乱序", "https://meta.appinn.net/t/5002")],
        target_buyers="Win11 用户",
        mvp_plan="恢复布局",
        monetization="买断",
        alternatives_and_risks="",
        github_search_queries=["任务栏 图标", "taskbar icon order"],
        score=24,
    )

    def partial_error_checker(queries: list[str], _d: date) -> GitHubCheckResult:
        return GitHubCheckResult(
            status="mature_found",
            queries=queries,
            blocking_repos=[
                GitHubRepoMatch("Ferris-echo/FerrisPulse", 270, "https://github.com/Ferris-echo/FerrisPulse")
            ],
            error="taskbar icon order: HTTP 403 rate limit",
        )

    res = run_opportunity_radar(
        raw_items=raw_items,
        today="2026-12-24",
        out_dir=tmp_path / "out_partial_err",
        candidate_extractor=lambda _items: [cand],
        github_checker=partial_error_checker,
        competitor_judge=lambda _c, _repos: [],
    )
    assert res.primary is None
    assert len(res.unverified_candidates) == 1
    assert "403" in res.unverified_candidates[0]["error"]


def test_history_recent_titles_keeps_yesterday_first_when_over_15_entries(tmp_path: Path) -> None:
    from vibe_radar.history import load_recent_history_bundle, record_history_entry

    hist_file = tmp_path / "opportunity_history.json"
    # 连续写入 7 天 × 3 个标题 = 21 个历史标题
    for day_offset in range(1, 8):
        d = date(2026, 12, 16 + day_offset)  # 12-17 .. 12-23
        record_history_entry(
            hist_file,
            run_day=d,
            work_date=d.isoformat(),
            topic_key=f"topic_{day_offset}",
            title=f"主推_{d.isoformat()}",
            backup_titles=[f"备选A_{d.isoformat()}", f"备选B_{d.isoformat()}"],
            source_urls=[f"https://example.com/{day_offset}"],
        )

    bundle = load_recent_history_bundle(
        hist_file, date(2026, 12, 24), window_days=14, include_today=False
    )
    # 必须按最新优先排序：取前 15 条时昨天（12-23）与前天（12-22）都在最前面
    top15 = bundle.recent_titles[:15]
    assert top15[0] == "主推_2026-12-23"
    assert "备选A_2026-12-23" in top15
    assert "主推_2026-12-22" in top15
    assert "主推_2026-12-17" not in top15
