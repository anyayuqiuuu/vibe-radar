"""真痛点降噪门禁测试：覆盖公告、招聘、自荐、内部队列、闲聊、股市合规与用户屏蔽词。"""

from __future__ import annotations

from vibe_radar.filters import (
    filter_pain_items,
    is_noise_item,
    is_qualified_pain_item,
    is_stock_quant_text,
    rank_pain_items,
)


def test_filter_pain_items_rejects_noise_and_keeps_genuine_software_pain() -> None:
    noisy_items = [
        {
            "source": "obsidian_zh_ask",
            "title": "Insider 版本 v1.16.0 开始测试",
            "summary": "新增图片批量处理和文件整理优化",
            "url": "https://forum-zh.obsidian.md/t/topic/63684",
        },
        {
            "source": "obsidian_zh_ask",
            "title": "移动端 Insider 版本 v1.15.1 中文介绍",
            "summary": "AI 工作流说明",
            "url": "https://forum-zh.obsidian.md/t/topic/63549",
        },
        {
            "source": "obsidian_zh_ask",
            "title": "v1.15.1 公开发布",
            "summary": "修复若干 bug",
            "url": "https://forum-zh.obsidian.md/t/topic/63573",
        },
        {
            "source": "v2ex_latest",
            "title": "［东京］招 IT 软件开发工程师｜Python 方向",
            "summary": "欢迎投递简历",
            "url": "https://www.v2ex.com/t/1266620",
        },
        {
            "source": "v2ex_ideas",
            "title": "受够了切 5 个软件，我做了个协作行程工作台 Jourvay",
            "summary": "开源工具欢迎试用",
            "url": "https://www.v2ex.com/t/1264846",
        },
        {
            "source": "v2ex_latest",
            "title": "[OrbiPin] 一个 iOS App，让你定制小组件和自动化程序",
            "summary": "最近做了一个 iOS App，现在已经开放公测，欢迎朋友们试试",
            "url": "https://www.v2ex.com/t/1266616",
        },
        {
            "source": "github_issues",
            "title": "[QUEUE] Claude — CONTINUATION 01 · successor to #3443 (rollover at cap)",
            "summary": "internal automation queue",
            "url": "https://github.com/org/repo/issues/1",
        },
        {
            "source": "appinn_ask_rss",
            "title": "手机钢化膜价格参差不齐，有没有什么土方法辨别真假",
            "summary": "贴膜选购求助",
            "url": "https://meta.appinn.net/t/topic/98788",
        },
        {
            "source": "v2ex_qna",
            "title": "求推荐一个自动选股策略和量化交易脚本",
            "summary": "想做 A股打板和股票预测工具",
            "url": "https://www.v2ex.com/t/999001",
        },
    ]

    real_items = [
        {
            "source": "appinn_ask_rss",
            "title": "想重新做一个公司内部的报告自动化工具，有推荐的开发思路吗",
            "summary": "公司不同部门报告模板不一样，需要自动填充",
            "url": "https://meta.appinn.net/t/topic/96853",
        },
        {
            "source": "appinn_ask_rss",
            "title": "StartAllBack 下任务栏图标顺序,资源管理器重启后全部错乱,有办法固定指定顺序吗?",
            "summary": "每次重启 explorer.exe 任务栏图标全乱",
            "url": "https://meta.appinn.net/t/topic/96744",
        },
    ]

    qualified, noise_count = filter_pain_items(noisy_items + real_items)
    assert noise_count == len(noisy_items)
    assert [it["url"] for it in qualified] == [it["url"] for it in real_items]


def test_custom_blocked_keywords_and_ask_only_sources() -> None:
    item = {
        "source": "my_custom_qa",
        "title": "Windows 多显示器窗口布局同步",
        "summary": "有没有什么办法可以一键恢复双屏窗口位置？手动拖太痛苦了",
        "url": "https://forum.example.org/t/10",
    }
    # 非求助专区且标题不带问号/求助词时默认不通过
    assert not is_qualified_pain_item(item, ask_only_sources=frozenset())
    # 加入 ask_only_sources 后允许正文明确求助意图放行
    assert is_qualified_pain_item(item, ask_only_sources=frozenset({"my_custom_qa"}))
    # 命中用户自定义屏蔽词时直接剔除
    assert is_noise_item(item, blocked_keywords=("多显示器",))
    assert not is_qualified_pain_item(
        item,
        ask_only_sources=frozenset({"my_custom_qa"}),
        blocked_keywords=("多显示器",),
    )


def test_troubleshooting_stock_quant_english_modifiers_and_engagement_ranking() -> None:
    items = [
        # 纯故障排查（无替代工具诉求）应剔除
        {
            "source": "appinn_ask_rss",
            "title": "CotEditor 里输入算式自动出结果的功能消失了怎么找回",
            "summary": "更新版本后突然找不到这个设置了",
            "url": "https://meta.appinn.net/t/topic/97453",
            "engagement": 2,
        },
        # 股市/量化合规拦截
        {
            "source": "v2ex_qna",
            "title": "求推荐一个 A股看盘盯盘与量化回测因子工具",
            "summary": "做多因子选股策略",
            "url": "https://www.v2ex.com/t/888001",
            "engagement": 50,
        },
        # 英文带多修饰词的求软件帖应放行
        {
            "source": "softwarerecs_se",
            "title": "Looking for a free offline PDF printer software for Windows",
            "summary": "Need local batch PDF export without cloud upload",
            "url": "https://softwarerecs.stackexchange.com/questions/9001",
            "engagement": 18,
        },
        # 高互动真实求助
        {
            "source": "v2ex_qna",
            "title": "求推荐本地离线批量处理 Excel 表格的工具",
            "summary": "手动复制粘贴太痛苦了",
            "url": "https://www.v2ex.com/t/888002",
            "engagement": 40,
        },
        # 低互动真实求助
        {
            "source": "appinn_ask_rss",
            "title": "求推荐本地离线批量处理 Excel 表格的工具",
            "summary": "手动复制粘贴太痛苦了",
            "url": "https://meta.appinn.net/t/888003",
            "engagement": 0,
        },
    ]

    assert is_stock_quant_text("quant backtesting strategy for stock screener")
    qualified, noise_count = filter_pain_items(items)
    assert noise_count == 2
    assert len(qualified) == 3

    ranked = rank_pain_items(qualified, limit=10)
    # 相同文本下高互动条目应排在 0 互动条目之前
    urls = [it["url"] for it in ranked]
    assert urls.index("https://www.v2ex.com/t/888002") < urls.index("https://meta.appinn.net/t/888003")
    assert "https://softwarerecs.stackexchange.com/questions/9001" in urls
