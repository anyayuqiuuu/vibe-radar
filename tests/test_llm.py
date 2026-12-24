"""OpenAI 兼容 HTTP 客户端、JSON 提取、3 槽检索词防逃逸与语义竞品复核测试。"""

from __future__ import annotations

import json
import pytest

from vibe_radar.llm import (
    LLMConfig,
    OpenAICompatClient,
    extract_candidates_via_llm,
    extract_json_object,
    judge_github_competitors,
    judge_github_competitors_batch,
    normalize_search_queries,
    resolve_chat_completions_url,
)
from vibe_radar.models import GitHubRepoMatch, OpportunityCandidate, OpportunitySourceLink


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://api.openai.com/v1", "https://api.openai.com/v1/chat/completions"),
        ("https://api.deepseek.com/v1/", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.deepseek.com", "https://api.deepseek.com/v1/chat/completions"),
        ("https://api.siliconflow.cn/v1/chat/completions", "https://api.siliconflow.cn/v1/chat/completions"),
        ("http://localhost:11434/v1", "http://localhost:11434/v1/chat/completions"),
    ],
)
def test_resolve_chat_completions_url(base_url: str, expected: str) -> None:
    assert resolve_chat_completions_url(base_url) == expected


def test_extract_json_object_handles_think_tags_and_code_fences() -> None:
    raw = (
        "<think>让我分析一下这些帖子，包含一个花括号 {not json} 干扰。</think>\n"
        "下面是最终结果：\n"
        "```json\n"
        '{"candidates": [{"title": "测试工具"}], "ok": true}\n'
        "```\n"
    )
    parsed = extract_json_object(raw)
    assert parsed["ok"] is True
    assert parsed["candidates"][0]["title"] == "测试工具"


def test_extract_json_object_survives_odd_quotes_unclosed_braces_and_leading_empty_dict() -> None:
    # 1. 正文含奇数个英文双引号（如 27" 显示器）
    assert extract_json_object('针对 27" 显示器场景：\n{"ok": 1}') == {"ok": 1}
    # 2. 正文含未闭合 '{'
    assert extract_json_object('说明 {草稿：\n{"ok": 2}') == {"ok": 2}
    # 3. 正文先出现占位符空字典 '{}'，不得吞掉后面的真实 JSON 对象
    assert extract_json_object('占位符 {} 已替换：\n{"ok": 3}') == {"ok": 3}
    # 4. 仅存在空字典时仍正常返回 '{}'
    assert extract_json_object("结果为空：{}") == {}


def test_llm_config_from_env_returns_none_without_key() -> None:
    assert LLMConfig.from_env({}) is None
    cfg = LLMConfig.from_env(
        {
            "OPENAI_API_KEY": "sk-test",
            "OPENAI_BASE_URL": "https://api.deepseek.com/v1",
            "OPENAI_MODEL": "deepseek-chat",
        }
    )
    assert cfg is not None
    assert cfg.api_key == "sk-test"
    assert cfg.model == "deepseek-chat"


def test_extract_candidates_via_llm_enforces_3_slot_queries_and_verbatim_urls() -> None:
    real_items = [
        {
            "source": "appinn_ask_rss",
            "title": "StartAllBack 下任务栏图标顺序重启后错乱，有办法固定吗？",
            "summary": "每次重启 explorer 图标顺序全乱",
            "url": "https://meta.appinn.net/t/topic/96744",
        }
    ]

    captured: dict[str, object] = {}

    def fake_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> bytes:
        captured["url"] = url
        captured["auth"] = headers.get("Authorization")
        captured["req"] = json.loads(body.decode("utf-8"))
        content = json.dumps(
            {
                "candidates": [
                    {
                        "topic_key": "taskbar_order_locker",
                        "title": "StartAllBack 任务栏图标顺序快照与自动恢复工具",
                        "pain_summary": "重启资源管理器后任务栏图标乱序。",
                        "source_urls": [
                            "https://meta.appinn.net/t/topic/96744",
                            "https://fabricated.example.com/fake",
                        ],
                        "target_buyers": "Win11 桌面效率用户",
                        "mvp_plan": "保存注册表布局快照并在 explorer 重启后自动还原",
                        "monetization": "单机买断引流",
                        "alternatives_and_risks": "仅读写布局配置，不注入进程",
                        "core_category_zh": "任务栏 图标",
                        "core_category_en": "windows taskbar icon",
                        "niche_query": "StartAllBack taskbar order",
                        "score": 23,
                    },
                    {
                        "topic_key": "hallucinated_idea",
                        "title": "编造的需求",
                        "pain_summary": "无来源",
                        "source_urls": ["https://nonexistent.example.com/1"],
                        "target_buyers": "无",
                        "mvp_plan": "无",
                        "monetization": "无",
                        "alternatives_and_risks": "无",
                        "core_category_zh": "假词",
                        "core_category_en": "fake tool",
                        "niche_query": "fake niche",
                        "score": 30,
                    },
                ]
            },
            ensure_ascii=False,
        )
        return json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")

    client = OpenAICompatClient(
        LLMConfig(api_key="sk-demo", base_url="https://api.deepseek.com/v1", model="deepseek-chat"),
        http_post=fake_post,
    )
    candidates = extract_candidates_via_llm(real_items, client)

    assert captured["url"] == "https://api.deepseek.com/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-demo"
    assert len(candidates) == 1
    assert candidates[0].topic_key == "taskbar_order_locker"
    assert [s.url for s in candidates[0].source_links] == ["https://meta.appinn.net/t/topic/96744"]
    assert candidates[0].github_search_queries == [
        "任务栏 图标",
        "windows taskbar icon",
        "StartAllBack taskbar order",
    ]


def test_judge_github_competitors_filters_only_confirmed_competitors() -> None:
    cand = OpportunityCandidate(
        topic_key="taskbar_order_locker",
        title="Win11 任务栏图标顺序锁定器",
        pain_summary="重启资源管理器后任务栏图标乱序。",
        source_links=[
            OpportunitySourceLink("appinn_ask_rss", "任务栏乱序", "https://meta.appinn.net/t/5002")
        ],
        target_buyers="Win11 用户",
        mvp_plan="快照并自动恢复任务栏图标顺序",
        monetization="单机买断",
        alternatives_and_risks="只读配置",
        github_search_queries=["任务栏 图标", "taskbar icon order"],
        score=24,
    )
    repos = [
        GitHubRepoMatch(
            full_name="Ferris-echo/FerrisPulse",
            stars=270,
            url="https://github.com/Ferris-echo/FerrisPulse",
            description="电竞外设任务栏电量管理",
        ),
        GitHubRepoMatch(
            full_name="real/TaskbarPinLocker",
            stars=450,
            url="https://github.com/real/TaskbarPinLocker",
            description="Lock and restore Windows taskbar icon order",
        ),
    ]

    def fake_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> bytes:
        reply = json.dumps({"competing_full_names": ["real/TaskbarPinLocker"]})
        return json.dumps({"choices": [{"message": {"content": reply}}]}).encode("utf-8")

    client = OpenAICompatClient(LLMConfig(api_key="sk-demo"), http_post=fake_post)
    confirmed = judge_github_competitors(cand, repos, client)
    assert [r.full_name for r in confirmed] == ["real/TaskbarPinLocker"]


def test_normalize_search_queries_caps_word_count_and_dedupes() -> None:
    qs = normalize_search_queries(
        [
            '"batch rename gui tool ultra minimal"',
            "BATCH RENAME GUI TOOL",
            "批量重命名",
            "extra 4th query",
            "5th ignored",
        ]
    )
    assert qs == ["batch rename gui tool", "批量重命名", "extra 4th query"]


def test_extract_candidates_retries_passes_avoid_topics_and_drops_stock_quant() -> None:
    real_items = [
        {
            "source": "appinn_ask_rss",
            "title": "求推荐本地离线表格异常核对小工具",
            "summary": "手动核对太慢",
            "url": "https://meta.appinn.net/t/topic/70001",
            "engagement": 16,
        }
    ]
    attempts = {"n": 0}
    seen_prompt = {"text": ""}

    def flaky_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> bytes:
        attempts["n"] += 1
        req = json.loads(body.decode("utf-8"))
        seen_prompt["text"] = req["messages"][1]["content"]
        if attempts["n"] == 1:
            raise RuntimeError("transient 502")
        content = json.dumps(
            {
                "candidates": [
                    {
                        "topic_key": "stock_helper",
                        "title": "A股量化回测选股助手",
                        "pain_summary": "帮股民看盘选股",
                        "source_urls": ["https://meta.appinn.net/t/topic/70001"],
                        "target_buyers": "股民",
                        "mvp_plan": "量化策略回测",
                        "monetization": "订阅",
                        "alternatives_and_risks": "无",
                        "core_category_zh": "量化 回测",
                        "core_category_en": "quant backtest",
                        "niche_query": "stock screener",
                        "score": 25,
                    },
                    {
                        "topic_key": "sheet_diff_check",
                        "title": "门店对账表差异标红小工具",
                        "pain_summary": "多门店月表手工核对容易漏项。",
                        "source_urls": ["https://meta.appinn.net/t/topic/70001"],
                        "target_buyers": "财务行政",
                        "mvp_plan": "本地对比两张表并导出差异行",
                        "monetization": "单机买断",
                        "alternatives_and_risks": "只读原表",
                        "core_category_zh": "表格 对比",
                        "core_category_en": "excel diff",
                        "niche_query": "excel 对账 差异",
                        "score": 21,
                    },
                ]
            },
            ensure_ascii=False,
        )
        return json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")

    client = OpenAICompatClient(LLMConfig(api_key="sk-demo"), http_post=flaky_post)
    cands = extract_candidates_via_llm(
        real_items,
        client,
        avoid_topics=["昨日已推方向"],
        max_attempts=2,
        retry_backoff_seconds=0.0,
        sleep_fn=lambda _s: None,
    )
    assert attempts["n"] == 2
    assert "昨日已推方向" in seen_prompt["text"]
    assert '"engagement": 16' in seen_prompt["text"]
    # 股市/量化候选应被产出侧合规红线硬拦截，只剩合法的 sheet_diff_check
    assert [c.topic_key for c in cands] == ["sheet_diff_check"]


def test_judge_github_competitors_batch_passes_pushed_at_size_and_fails_closed_on_missing_key() -> None:
    c1 = OpportunityCandidate(
        topic_key="idea_one",
        title="任务栏锁定器",
        pain_summary="固定图标顺序",
        source_links=[],
        target_buyers="Win11",
        mvp_plan="恢复布局",
        monetization="买断",
        alternatives_and_risks="",
        github_search_queries=["taskbar icon"],
        score=20,
    )
    c2 = OpportunityCandidate(
        topic_key="idea_two",
        title="文件启动器",
        pain_summary="Listary 替代",
        source_links=[],
        target_buyers="Win11",
        mvp_plan="快速搜索",
        monetization="买断",
        alternatives_and_risks="",
        github_search_queries=["Listary alternative"],
        score=20,
    )
    r1 = GitHubRepoMatch(
        full_name="noise/battery",
        stars=270,
        url="https://github.com/noise/battery",
        pushed_at="2026-12-01T00:00:00Z",
        size_kb=200,
        description="Mouse battery in taskbar",
    )
    r2 = GitHubRepoMatch(
        full_name="LingCore/WinShun",
        stars=2371,
        url="https://github.com/LingCore/WinShun",
        pushed_at="2026-12-23T00:00:00Z",
        size_kb=300994,
        description="Windows launcher",
    )

    seen = {"body": ""}

    def fake_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> bytes:
        seen["body"] = body.decode("utf-8")
        # 故意省略 idea_two，验证失败闭环保留 r2
        reply = json.dumps({"results": {"idea_one": []}})
        return json.dumps({"choices": [{"message": {"content": reply}}]}).encode("utf-8")

    client = OpenAICompatClient(LLMConfig(api_key="sk-demo"), http_post=fake_post)
    judged = judge_github_competitors_batch([(c1, [r1]), (c2, [r2])], client)
    assert "300994" in seen["body"]
    assert "2026-12-23" in seen["body"]
    assert judged["idea_one"] == []
    assert [r.full_name for r in judged["idea_two"]] == ["LingCore/WinShun"]
