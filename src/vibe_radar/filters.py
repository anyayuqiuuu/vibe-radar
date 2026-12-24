"""Layer 2 强降噪与真痛点门禁：同时检查标题与摘要头部，硬拦截噪音、自荐与违规金融帖。"""

from __future__ import annotations

import html
import math
import re
from typing import Any, Collection, Sequence

_HTML_TAG_RE = re.compile(r"<[^>]+>")

DEFAULT_ASK_ONLY_SOURCES: frozenset[str] = frozenset(
    {"appinn_ask_rss", "obsidian_zh_ask", "v2ex_qna", "hn_ask", "softwarerecs_se"}
)

_STOCK_QUANT_RE = re.compile(
    r"(?:荐股|炒股|股市|股票|a股|美股|港股|k线|看盘|盯盘|选股|打板|涨停|"
    r"量化(?:回测|交易|策略|因子|选股)|实盘(?:交易|炒股)|期货(?:交易|策略)|"
    r"币圈|炒币|合约(?:交易|量化)|"
    r"\b(?:stock\s+(?:screen\w*|trad\w*|pick\w*|market|predict\w*)|"
    r"quant(?:itative)?\s+(?:trad\w*|backtest\w*|strateg\w*)|"
    r"crypto\s+trad\w*)\b)",
    re.IGNORECASE,
)

_TROUBLESHOOTING_ONLY_TITLE_RE = re.compile(
    r"(?:功能消失了|怎么找回|如何找回|打不开怎么办|闪退怎么办|突然打不开|突然闪退|无法启动怎么办)",
    re.IGNORECASE,
)
_TOOL_SEEKING_OVERRIDE_RE = re.compile(
    r"(?:替代品|平替|求推荐|求一款|求一个|有没有.{0,15}(?:软件|工具|插件|替代|脚本)|alternative\s+to|looking\s+for)",
    re.IGNORECASE,
)

PAIN_SIGNAL_WORDS: tuple[tuple[str, int], ...] = (
    ("求助", 3),
    ("救助", 3),
    ("求推荐", 3),
    ("求一款", 3),
    ("求一个", 3),
    ("替代品", 3),
    ("平替", 3),
    ("有没有", 2),
    ("怎么", 2),
    ("如何", 2),
    ("有办法", 2),
    ("痛点", 3),
    ("麻烦", 2),
    ("手动", 3),
    ("手工", 3),
    ("重复", 3),
    ("开发思路", 3),
    ("定制", 3),
    ("外包", 3),
    ("help wanted", 2),
    ("alternative to", 3),
    ("looking for", 2),
    ("automation", 2),
    ("workflow", 2),
)

_NOISE_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 版本公告 / 更新日志 / 测试说明
    re.compile(r"\binsider\s*版本\b", re.IGNORECASE),
    re.compile(
        r"(?:开始测试|公开发布|中文介绍|更新日志|发布说明|release\s*notes?|changelog)\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bv?\d+\.\d+(?:\.\d+)?\b.{0,12}(?:公开发布|正式发布|开始测试|中文介绍|发布[:：]|上线|released?)",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*(?:移动端\s*)?v\d+\.\d+(?:\.\d+)?\b", re.IGNORECASE),
    # 招聘 / 求职 / 内推
    re.compile(r"(?:招聘|社招|校招|内推|诚聘|急招)", re.IGNORECASE),
    re.compile(
        r"招\s*(?:it|软件|开发|工程师|前端|后端|全栈|运维|测试|产品|实习)",
        re.IGNORECASE,
    ),
    # 别人已经做成并开源/发布的自荐贴（非未解决痛点）
    re.compile(r"^\s*(?:\[分享创造\]|show\s+hn\s*:)", re.IGNORECASE),
    re.compile(
        r"(?:开源了|开源两份|顺便开源|做了一款|做了个|我做了个?|我把.{1,20}包了个壳|朋友做了个?|开发了一个.{1,30}(?:软件|工具|插件|应用|app))",
        re.IGNORECASE,
    ),
    # GitHub 仓库内部任务队列 / 看板
    re.compile(
        r"^\s*(?:backlog\s*:|\[queue\]|\[registry\]|now\s*[—–-]|board\s*:)",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:handoff|rollover at)\b", re.IGNORECASE),
    # 明显非软件工具的闲聊 / 购物 / 情感 / 生活贴
    re.compile(
        r"(?:感情帖|情感连接|钢化膜|健身第|商\s*k|提桶跑路|建了个.{0,15}群|a\s*片|今年买到最值|想要买一个笔记本|usb\s*hub|国外手机号|被网暴|个体工商户|冬至|去趟)",
        re.IGNORECASE,
    ),
    # 合规红线：股市 / 量化交易 / 投资建议
    _STOCK_QUANT_RE,
)

_NOISE_SUMMARY_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 软广 / 隐形自荐（标题看不出，摘要开头暴露已做完求试用）
    re.compile(
        r"(?:最近做了个?|我做了个?|我们做了个?|现已开源|已开放公测|开放公测|欢迎大家试用|欢迎朋友们试试|欢迎体验)",
        re.IGNORECASE,
    ),
    _STOCK_QUANT_RE,
)

_PAIN_INTENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:求助|救助|求推荐|求一款|求一个|求大佬|求教|请教)", re.IGNORECASE),
    re.compile(r"寻找.{0,20}(?:软件|工具|插件|脚本|替代|方案|应用)", re.IGNORECASE),
    re.compile(
        r"(?:有没有|有无).{0,25}(?:软件|工具|插件|脚本|替代|办法|方案|方法|神器|应用|app)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:替代品|平替|alternative\s+to|similar\s+to|"
        r"(?:looking\s+for|need|seeking)\s+(?:a\s+|an\s+|some\s+)?[^\n.!?]{0,45}\b(?:tool|app|software|plugin|script|utility|extension|program|way|alternative)\b|"
        r"recommend(?:ation)?s?\s+(?:for|of)\b)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:怎么|如何|有办法).{0,24}(?:解决|实现|处理|自动|批量|固定|整合|提取|汇总|整理|归档|生成|导出|清洗|转换|同步|去重|消除|根治|添加|避免|防止)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:有大佬能(?:搞|做|写)|开发思路|痛点|太痛苦|太累|太耗时|太麻烦|手工.{0,12}(?:麻烦|太慢|出错|耗时|痛苦|累)|手动.{0,12}(?:麻烦|太慢|出错|耗时|痛苦|累)|重复.{0,12}(?:操作|工作|填表|复制))",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:定制|外包|help\s+wanted|feature\s+request|how\s+do\s+i\s+automate|"
        r"is\s+there\s+(?:a|an|any)\s+[^\n.!?]{0,45}\b(?:tool|app|software|plugin|script|utility|extension|way)\b)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:如何|怎么).{0,20}(?:解决|修复).{0,15}(?:冲突|错乱)", re.IGNORECASE),
)

_TECH_WORKFLOW_CONTEXT_RE = re.compile(
    r"(?:软件|工具|插件|脚本|代码|程序|系统|桌面|窗口|浏览器|文件|表格|excel|xlsx|csv|pdf|word|markdown|文档|报告|报表|"
    r"截图|ocr|翻译|书签|任务栏|快捷键|剪贴板|同步|备份|自动|批量|数据|接口|api|ai|agent|skill|obsidian|notion|"
    r"飞书|微信|电脑|windows|win10|win11|mac|macos|linux|ios|android|chrome|edge|firefox|steam|vscode|github|ssh|"
    r"coteditor|listary|snipaste|startallback|templater|electron|python|cli|workflow|automation|app|tool|plugin|"
    r"script|software|desktop|spreadsheet|invoice|template|printer|emulator|editor|重命名|归档|剪藏|水印|扫描|排版|电子书|克隆|中间层)",
    re.IGNORECASE,
)


def is_stock_quant_text(text: str) -> bool:
    """合规红线检测：是否涉及股市、量化交易、币圈合约或投资建议。"""
    return bool(text and _STOCK_QUANT_RE.search(text))


def strip_html(text: str) -> str:
    if not text:
        return ""
    cleaned = _HTML_TAG_RE.sub(" ", text)
    cleaned = html.unescape(cleaned)
    return " ".join(cleaned.split())


def _as_item_dict(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return item
    if hasattr(item, "to_dict"):
        return item.to_dict()
    return {
        "source": getattr(item, "source", ""),
        "title": getattr(item, "title", ""),
        "url": getattr(item, "url", ""),
        "summary": getattr(item, "summary", ""),
        "published_at": getattr(item, "published_at", None),
        "engagement": getattr(item, "engagement", 0),
    }


def is_noise_item(
    item: Any,
    *,
    blocked_keywords: Sequence[str] = (),
) -> bool:
    """识别并硬排除版本公告、招聘、已开源自荐、内部看板、生活闲聊、纯故障排查、金融违规及自定义屏蔽词。"""
    row = _as_item_dict(item)
    title = str(row.get("title") or "").strip()
    if not title or len(title) < 4:
        return True
    for pattern in _NOISE_TITLE_PATTERNS:
        if pattern.search(title):
            return True
    summary_head = strip_html(str(row.get("summary") or ""))[:260]
    if summary_head and any(p.search(summary_head) for p in _NOISE_SUMMARY_PATTERNS):
        return True
    if _TROUBLESHOOTING_ONLY_TITLE_RE.search(title):
        combined_head = f"{title}\n{summary_head}"
        if not _TOOL_SEEKING_OVERRIDE_RE.search(combined_head):
            return True
    if blocked_keywords:
        haystack = f"{title}\n{summary_head}".casefold()
        for kw in blocked_keywords:
            token = kw.strip().casefold()
            if token and token in haystack:
                return True
    return False


def is_qualified_pain_item(
    item: Any,
    *,
    ask_only_sources: Collection[str] = DEFAULT_ASK_ONLY_SOURCES,
    blocked_keywords: Sequence[str] = (),
) -> bool:
    """真痛点门禁：必须非噪音、具备明确求助/找工具/痛点意图，且属于软件或办公效率上下文。"""
    row = _as_item_dict(item)
    if is_noise_item(row, blocked_keywords=blocked_keywords):
        return False

    title = str(row.get("title") or "").strip()
    summary = strip_html(str(row.get("summary") or ""))[:400]
    source = str(row.get("source") or "").strip().lower()
    combined = f"{title}\n{summary}"

    if not _TECH_WORKFLOW_CONTEXT_RE.search(combined):
        return False

    if any(p.search(title) for p in _PAIN_INTENT_PATTERNS):
        return True

    ask_set = {s.strip().lower() for s in ask_only_sources}
    is_question_title = title.endswith(("?", "？")) or source in ask_set
    if is_question_title and any(p.search(summary) for p in _PAIN_INTENT_PATTERNS):
        return True

    return False


def filter_pain_items(
    raw_items: Sequence[Any],
    *,
    ask_only_sources: Collection[str] = DEFAULT_ASK_ONLY_SOURCES,
    blocked_keywords: Sequence[str] = (),
) -> tuple[list[dict[str, Any]], int]:
    """返回 (通过真痛点门禁的去重帖子列表, 被淘汰噪音条数)。"""
    qualified: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    noise_count = 0

    for item in raw_items:
        row = _as_item_dict(item)
        url = str(row.get("url") or "").strip()
        norm_url = url.rstrip("/").casefold()
        if not norm_url or norm_url in seen_urls:
            continue
        seen_urls.add(norm_url)
        if is_qualified_pain_item(
            row,
            ask_only_sources=ask_only_sources,
            blocked_keywords=blocked_keywords,
        ):
            qualified.append(row)
        else:
            noise_count += 1

    return qualified, noise_count


def rank_pain_items(
    items: Sequence[dict[str, Any]],
    *,
    ask_only_sources: Collection[str] = DEFAULT_ASK_ONLY_SOURCES,
    limit: int = 25,
    per_source_min_quota: int = 2,
) -> list[dict[str, Any]]:
    """按痛点信号 + 求助专区 + 社区互动热度对数加权排序，并按来源保底取样防单源垄断。"""
    ask_set = {s.strip().lower() for s in ask_only_sources}
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, item in enumerate(items):
        title = str(item.get("title") or "")
        summary = strip_html(str(item.get("summary") or ""))[:300]
        haystack = f"{title}\n{summary}".lower()
        score = sum(w for kw, w in PAIN_SIGNAL_WORDS if kw in haystack)
        if str(item.get("source") or "").strip().lower() in ask_set:
            score += 3
        try:
            eng = max(0, int(item.get("engagement") or 0))
        except (TypeError, ValueError):
            eng = 0
        if eng > 0:
            score += min(int(math.log2(eng + 1)), 6)
        scored.append((score, -idx, item))

    scored.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    if limit <= 0 or len(scored) <= limit:
        return [entry[2] for entry in scored]

    selected_indices: set[int] = set()
    selected: list[tuple[int, int, dict[str, Any]]] = []

    def _pick(pos: int) -> None:
        if pos not in selected_indices and len(selected) < limit:
            selected_indices.add(pos)
            selected.append(scored[pos])

    if per_source_min_quota > 0:
        by_source: dict[str, list[int]] = {}
        for pos, (_sc, _nidx, item) in enumerate(scored):
            src = str(item.get("source") or "unknown").strip().lower()
            by_source.setdefault(src, []).append(pos)
        for positions in by_source.values():
            for pos in positions[:per_source_min_quota]:
                _pick(pos)

    for pos in range(len(scored)):
        if len(selected) >= limit:
            break
        _pick(pos)

    selected.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    return [entry[2] for entry in selected]
