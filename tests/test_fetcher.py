"""公开数据源抓取、去重、脱敏、503 重试与多格式解析测试。"""

from __future__ import annotations

from datetime import date
import gzip
import json
import ssl
import urllib.error

from vibe_radar.config import SourceConfig
from vibe_radar.fetcher import fetch_all_sources, fetch_source


def test_fetch_all_sources_parses_all_formats_dedupes_redacts_and_isolates_errors() -> None:
    sources = [
        SourceConfig("v2ex_qna", "https://www.v2ex.com/api/topics/show.json?node_name=qna", "v2ex", ask_only=True),
        SourceConfig("appinn_ask", "https://meta.appinn.net/c/ask/7.rss", "rss", ask_only=True),
        SourceConfig("discourse_json", "https://forum.example.org/c/help/6.json", "discourse", ask_only=True),
        SourceConfig("hn_ask", "https://hn.algolia.com/api/v1/search_by_date?tags=ask_hn", "hacker_news", ask_only=True),
        SourceConfig("gh_issues", "https://api.github.com/search/issues?q=help", "github_issues"),
        SourceConfig("disabled_src", "https://example.com/disabled.rss", "rss", enabled=False),
        SourceConfig("broken_rss", "https://example.com/broken.xml", "rss"),
    ]

    responses: dict[str, bytes] = {
        "https://www.v2ex.com/api/topics/show.json?node_name=qna": json.dumps(
            [
                {
                    "title": "求一个自动整理 Excel 表格的小工具",
                    "url": "https://www.v2ex.com/t/101/",
                    "content": "联系我 test@example.com 或 13900139000",
                    "created": 1797120000,
                },
                {
                    "title": "重复链接应去重",
                    "url": "https://www.v2ex.com/t/101",
                    "content": "duplicate",
                    "created": 1797120001,
                },
            ]
        ).encode("utf-8"),
        "https://meta.appinn.net/c/ask/7.rss": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<rss><channel>"
            "<item><title>求推荐任务栏图标顺序固定工具</title>"
            "<link>https://meta.appinn.net/t/topic/96744</link>"
            "<description>我的路径 C:\\Users\\bob\\app.exe 报错</description>"
            "<pubDate>Tue, 22 Dec 2026 10:00:00 GMT</pubDate></item>"
            "</channel></rss>"
        ).encode("utf-8"),
        "https://forum.example.org/c/help/6.json": json.dumps(
            {
                "topic_list": {
                    "topics": [
                        {
                            "id": 88,
                            "slug": "how-to-batch-export",
                            "title": "如何批量导出模板报告？",
                            "excerpt": "手工填写太耗时",
                            "bumped_at": "2026-12-22T08:00:00Z",
                        }
                    ]
                }
            }
        ).encode("utf-8"),
        "https://hn.algolia.com/api/v1/search_by_date?tags=ask_hn": json.dumps(
            {
                "hits": [
                    {
                        "objectID": "424242",
                        "title": "Ask HN: Looking for an offline invoice parser tool",
                        "story_text": "Manual CSV matching takes hours",
                        "created_at": "2026-12-22T09:00:00Z",
                    }
                ]
            }
        ).encode("utf-8"),
        "https://api.github.com/search/issues?q=help": json.dumps(
            {
                "items": [
                    {
                        "title": "Feature request: automate PDF table export",
                        "html_url": "https://github.com/org/repo/issues/12",
                        "body": "Runs on 10.0.0.5",
                        "updated_at": "2026-12-22T11:00:00Z",
                    }
                ]
            }
        ).encode("utf-8"),
    }

    def fake_fetcher(url: str, timeout: float) -> bytes:
        if "broken.xml" in url:
            raise TimeoutError("simulated timeout")
        return responses[url]

    result = fetch_all_sources(
        sources,
        today=date(2026, 12, 23),
        fetcher=fake_fetcher,
    )

    assert len(result.items) == 5
    assert len(result.errors) == 1
    assert result.errors[0]["source"] == "broken_rss"

    by_source = {it.source: it for it in result.items}
    assert "test@example.com" not in by_source["v2ex_qna"].summary
    assert "[REDACTED_EMAIL]" in by_source["v2ex_qna"].summary
    assert "[REDACTED_PHONE]" in by_source["v2ex_qna"].summary
    assert "[REDACTED_PATH]" in by_source["appinn_ask"].summary
    assert "[REDACTED_IP]" in by_source["gh_issues"].summary
    assert by_source["discourse_json"].url == "https://forum.example.org/t/how-to-batch-export/88"
    assert by_source["hn_ask"].url == "https://news.ycombinator.com/item?id=424242"
    assert "Manual CSV matching" in by_source["hn_ask"].summary


def test_fetch_source_retries_503_and_degrades_after_limit() -> None:
    src = SourceConfig("appinn_ask_rss", "https://meta.appinn.net/c/ask/7.rss", "rss", ask_only=True)
    rss_bytes = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<rss><channel><item><title>求助：自动汇总多份表格</title>"
        "<link>https://meta.appinn.net/t/topic/1</link></item></channel></rss>"
    ).encode("utf-8")

    attempts = {"n": 0}

    def flaky_fetcher(url: str, timeout: float) -> bytes:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", hdrs=None, fp=None)
        return rss_bytes

    items = fetch_source(
        src,
        fetcher=flaky_fetcher,
        max_503_retries=2,
        retry_backoff_seconds=0.0,
    )
    assert attempts["n"] == 3
    assert len(items) == 1

    def always_503(url: str, timeout: float) -> bytes:
        raise urllib.error.HTTPError(url, 503, "Service Unavailable", hdrs=None, fp=None)

    res = fetch_all_sources(
        [src],
        today=date(2026, 12, 23),
        fetcher=always_503,
        max_503_retries=2,
        retry_backoff_seconds=0.0,
    )
    assert res.items == []
    assert len(res.errors) == 1
    assert res.errors[0]["status"] == "degraded"
    assert res.errors[0]["reason"] == "http_503_service_unavailable"
    assert res.errors[0]["attempts"] == "3"


def test_fetch_parses_stackexchange_gzip_and_engagement_across_sources() -> None:
    sources = [
        SourceConfig(
            "softwarerecs_se",
            "https://api.stackexchange.com/2.3/questions?site=softwarerecs",
            "stackexchange",
            ask_only=True,
        ),
        SourceConfig("v2ex_qna", "https://www.v2ex.com/api/topics/show.json?node_name=qna", "v2ex", ask_only=True),
        SourceConfig("appinn_ask", "https://meta.appinn.net/c/ask/7.rss", "rss", ask_only=True),
        SourceConfig("hn_ask", "https://hn.algolia.com/api/v1/search_by_date?tags=ask_hn", "hacker_news", ask_only=True),
        SourceConfig("gh_issues", "https://api.github.com/search/issues?q=help", "github_issues"),
    ]
    se_payload = gzip.compress(
        json.dumps(
            {
                "items": [
                    {
                        "title": "Looking for a &quot;free&quot; offline PDF printer software",
                        "link": "https://softwarerecs.stackexchange.com/questions/12345",
                        "body": "<p>Need a local tool &amp; no watermark</p>",
                        "score": 5,
                        "answer_count": 3,
                        "last_activity_date": 1797120000,
                    }
                ]
            }
        ).encode("utf-8")
    )
    responses: dict[str, bytes] = {
        sources[0].url: se_payload,
        sources[1].url: json.dumps(
            [{"title": "求推荐工具", "url": "https://www.v2ex.com/t/777", "content": "x", "replies": 14}]
        ).encode("utf-8"),
        sources[2].url: (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<rss><channel><item><title>求工具</title>"
            "<link>https://meta.appinn.net/t/topic/888</link>"
            "<description>求助内容 10 个帖子 - 6 位参与者</description>"
            "</item></channel></rss>"
        ).encode("utf-8"),
        sources[3].url: json.dumps(
            {
                "hits": [
                    {
                        "objectID": "999",
                        "title": "Ask HN: Looking for a local tool",
                        "story_text": "<p>Need <b>fast</b> CLI</p>",
                        "points": 12,
                        "num_comments": 4,
                    }
                ]
            }
        ).encode("utf-8"),
        sources[4].url: json.dumps(
            {
                "items": [
                    {
                        "title": "Feature request: export CSV",
                        "html_url": "https://github.com/org/r/issues/9",
                        "body": "help",
                        "comments": 7,
                    }
                ]
            }
        ).encode("utf-8"),
    }

    res = fetch_all_sources(
        sources,
        today=date(2026, 12, 24),
        fetcher=lambda url, _t: responses[url],
        max_workers=4,
    )
    assert res.errors == []
    # 并发抓取必须保序输出
    assert [it.source for it in res.items] == [s.name for s in sources]
    by_src = {it.source: it for it in res.items}
    assert by_src["softwarerecs_se"].title == 'Looking for a "free" offline PDF printer software'
    assert by_src["softwarerecs_se"].summary == "Need a local tool & no watermark"
    assert by_src["softwarerecs_se"].engagement == 11
    assert by_src["v2ex_qna"].engagement == 14
    assert by_src["appinn_ask"].engagement == 14
    assert by_src["hn_ask"].engagement == 20
    assert "<b>" not in by_src["hn_ask"].summary
    assert by_src["gh_issues"].engagement == 7


def test_fetch_source_retries_transient_ssl_eof() -> None:
    src = SourceConfig("hn_ask", "https://hn.algolia.com/api/v1/search_by_date?tags=ask_hn", "hacker_news", ask_only=True)
    ok_payload = json.dumps(
        {"hits": [{"objectID": "101", "title": "Ask HN: Looking for a tool", "points": 3, "num_comments": 1}]}
    ).encode("utf-8")
    calls = {"n": 0}

    def flaky_ssl(url: str, timeout: float) -> bytes:
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError(ssl.SSLEOFError(8, "EOF occurred in violation of protocol"))
        return ok_payload

    items = fetch_source(src, fetcher=flaky_ssl, max_503_retries=2, retry_backoff_seconds=0.0)
    assert calls["n"] == 2
    assert len(items) == 1


def test_parse_rss_strips_html_before_truncation_while_keeping_tail_engagement() -> None:
    src = SourceConfig("appinn_ask", "https://meta.appinn.net/c/ask/7.rss", "rss", ask_only=True)
    long_html = (
        "<p>" + ("很长的求助说明 " * 120)
        + '<a href="https://example.com/very/long/url">点击查看</a></p>'
        + "<p>12 个帖子 - 5 位参与者</p>"
    )
    rss_bytes = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<rss><channel><item><title>求助：长文本测试</title>"
        f"<link>https://meta.appinn.net/t/topic/999</link>"
        f"<description><![CDATA[{long_html}]]></description>"
        f"</item></channel></rss>"
    ).encode("utf-8")

    items = fetch_source(src, fetcher=lambda _u, _t: rss_bytes)
    assert len(items) == 1
    # 尾部互动数应在截断前从完整摘要中提取出来：(12-1)+(5-1)=15
    assert items[0].engagement == 15
    # 截断后不应残留半截 HTML 标签
    assert "<a " not in items[0].summary
    assert "<p>" not in items[0].summary


def test_fetch_source_retries_proxy_502_and_504() -> None:
    src = SourceConfig("v2ex_qna", "https://www.v2ex.com/api/topics/show.json?node_name=qna", "v2ex", ask_only=True)
    ok_payload = json.dumps(
        [{"title": "求助工具", "url": "https://www.v2ex.com/t/50201", "content": "ok", "replies": 2}]
    ).encode("utf-8")
    calls = {"n": 0}

    def flaky_proxy(url: str, timeout: float) -> bytes:
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", hdrs=None, fp=None)
        if calls["n"] == 2:
            raise urllib.error.HTTPError(url, 504, "Gateway Timeout", hdrs=None, fp=None)
        return ok_payload

    items = fetch_source(src, fetcher=flaky_proxy, max_503_retries=2, retry_backoff_seconds=0.0)
    assert calls["n"] == 3
    assert len(items) == 1
