"""配置加载、合规域名拦截、.env 读取与隐私脱敏测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe_radar.config import (
    RadarConfig,
    SourceConfig,
    default_config,
    load_config,
    load_dotenv,
    save_config,
    validate_source,
)
from vibe_radar.privacy import redact_text


def test_default_config_matches_bundled_json_file() -> None:
    repo_default = Path(__file__).resolve().parents[1] / "config" / "sources.default.json"
    loaded_from_file = load_config(repo_default)
    in_memory = default_config()

    assert [s.name for s in loaded_from_file.sources] == [s.name for s in in_memory.sources]
    assert [s.url for s in loaded_from_file.sources] == [s.url for s in in_memory.sources]

    by_name = {s.name: s for s in loaded_from_file.sources}
    assert by_name["appinn_ask_rss"].url == "https://meta.appinn.net/c/ask/7.rss"
    assert by_name["obsidian_zh_ask"].url == "https://forum-zh.obsidian.md/c/6.rss"
    assert by_name["softwarerecs_se"].parser == "stackexchange"
    assert by_name["softwarerecs_se"].ask_only is True
    assert "-Backlog" in by_name["github_issues"].url
    assert "-QUEUE" in by_name["github_issues"].url
    assert loaded_from_file.github_gate.search_limit == 25
    assert loaded_from_file.github_gate.min_repo_size_kb == 5
    assert loaded_from_file.github_gate.max_blocking_repos == 12
    assert loaded_from_file.github_gate.per_query_blocking_quota == 4


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://www.reddit.com/r/SideProject/.json",
        "https://old.reddit.com/r/SaaS/new.rss",
        "https://redd.it/abc123",
        "https://api.producthunt.com/v2/api/graphql",
        "https://www.xiaohongshu.com/explore",
        "https://xhslink.com/xyz",
        "https://www.zhihu.com/hot",
        "https://mp.weixin.qq.com/s/abcdef",
        "ftp://example.com/feed.xml",
        "not-a-url",
    ],
)
def test_validate_source_rejects_disallowed_or_invalid_urls(bad_url: str) -> None:
    src = SourceConfig(name="blocked", url=bad_url, parser="rss")
    with pytest.raises(ValueError):
        validate_source(src)


def test_validate_source_rejects_unknown_parser() -> None:
    src = SourceConfig(name="weird", url="https://example.com/feed.xml", parser="unknown_fmt")
    with pytest.raises(ValueError, match="parser"):
        validate_source(src)


def test_save_and_load_config_roundtrip_and_defaults(tmp_path: Path) -> None:
    cfg_path = tmp_path / "vibe-radar.json"
    custom = RadarConfig(
        sources=(
            SourceConfig(
                name="custom_forum",
                url="https://forum.example.org/c/help/9.rss",
                parser="discourse",
                ask_only=True,
                enabled=True,
                note="自定义求助区",
            ),
        ),
    )
    save_config(custom, cfg_path)

    loaded = load_config(cfg_path)
    assert len(loaded.sources) == 1
    assert loaded.sources[0].name == "custom_forum"
    assert loaded.sources[0].ask_only is True
    assert loaded.github_gate.min_stars == 300
    assert loaded.github_gate.active_stars == 100
    assert loaded.radar.dedupe_days == 14


def test_load_config_merges_partial_user_json(tmp_path: Path) -> None:
    cfg_path = tmp_path / "partial.json"
    cfg_path.write_text(
        json.dumps(
            {
                "github_gate": {"min_stars": 500, "active_stars": 150},
                "filters": {"blocked_keywords": ["广告", "内推"]},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    loaded = load_config(cfg_path)
    assert loaded.github_gate.min_stars == 500
    assert loaded.github_gate.active_stars == 150
    assert loaded.github_gate.active_days == 365
    assert loaded.filters.blocked_keywords == ("广告", "内推")
    assert len(loaded.sources) >= 5


def test_load_dotenv_parses_values_without_overwriting_existing(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "# comment",
                'OPENAI_API_KEY="sk-from-dotenv"',
                "OPENAI_BASE_URL='https://api.deepseek.com/v1'",
                "OPENAI_MODEL=deepseek-chat",
                "EMPTY_VAL=",
            ]
        ),
        encoding="utf-8",
    )
    target_env = {"OPENAI_MODEL": "existing-model"}
    loaded = load_dotenv(env_file, environ=target_env)

    assert target_env["OPENAI_API_KEY"] == "sk-from-dotenv"
    assert target_env["OPENAI_BASE_URL"] == "https://api.deepseek.com/v1"
    assert target_env["OPENAI_MODEL"] == "existing-model"
    assert "OPENAI_API_KEY" in loaded
    assert "OPENAI_MODEL" not in loaded


def test_redact_text_masks_email_phone_paths_and_ipv4() -> None:
    raw = (
        "联系 alice.chen@example.com 或 +86-13812345678，"
        "日志位于 C:\\Users\\alice\\Desktop\\report.xlsx 和 /home/alice/data.csv，"
        "内网机器 192.168.1.42。"
    )
    cleaned = redact_text(raw)
    assert "alice.chen@example.com" not in cleaned
    assert "13812345678" not in cleaned
    assert "C:\\Users\\alice" not in cleaned
    assert "/home/alice" not in cleaned
    assert "192.168.1.42" not in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_PHONE]" in cleaned
    assert "[REDACTED_PATH]" in cleaned
    assert "[REDACTED_IP]" in cleaned
