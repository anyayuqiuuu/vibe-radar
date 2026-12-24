"""CLI 子命令离线集成测试：init、scan、check-github、sources list/add/test。"""

from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys

from vibe_radar.cli import CliDeps, main
from vibe_radar.models import GitHubCheckResult, GitHubRepoMatch


def test_cli_init_scaffolds_config_and_env_template_without_overwriting(
    tmp_path: Path, capsys
) -> None:
    rc = main(["init", "--dir", str(tmp_path)])
    assert rc == 0
    cfg_file = tmp_path / "vibe-radar.json"
    env_file = tmp_path / ".env.example"
    assert cfg_file.exists()
    assert env_file.exists()

    # 改写配置后不加 --force 不应覆盖
    cfg_file.write_text('{"custom": true}', encoding="utf-8")
    rc2 = main(["init", "--dir", str(tmp_path)])
    assert rc2 == 0
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == {"custom": True}

    # 加 --force 后重新生成默认配置
    rc3 = main(["init", "--dir", str(tmp_path), "--force"])
    assert rc3 == 0
    regenerated = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "sources" in regenerated


def test_cli_scan_offline_input_leads_and_json_output(tmp_path: Path, capsys) -> None:
    leads_file = tmp_path / "leads.json"
    leads_file.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "source": "v2ex_qna",
                        "title": "求助：每周手工合并 20 张门店 Excel 报表对账太痛苦了",
                        "summary": "有没有本地小工具可以自动汇总 Excel 表格并标出异常？",
                        "url": "https://www.v2ex.com/t/1001",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    deps = CliDeps(
        github_checker_factory=lambda _cache, _cfg, _sc: (
            lambda qs, _d: GitHubCheckResult(status="clear", queries=list(qs))
        )
    )
    rc = main(
        [
            "scan",
            "--input-leads",
            str(leads_file),
            "--out",
            str(out_dir),
            "--date",
            "2026-12-23",
            "--no-llm",
            "--json",
        ],
        deps=deps,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["extractor_mode"] == "rule"
    assert payload["primary"]["topic_key"] == "excel_report_automation"
    assert Path(payload["markdown_path"]).exists()
    assert Path(payload["json_path"]).exists()


def test_cli_check_github_reports_mature_clear_and_error_exit_codes(
    tmp_path: Path, capsys
) -> None:
    def fake_factory(_cache, _cfg, _sc):
        def _checker(qs: list[str], _d: date) -> GitHubCheckResult:
            if any("rename" in q.lower() for q in qs):
                return GitHubCheckResult(
                    status="mature_found",
                    queries=qs,
                    blocking_repos=[
                        GitHubRepoMatch("ilgnefz/once_power", 1137, "https://github.com/ilgnefz/once_power")
                    ],
                )
            if any("fail" in q.lower() for q in qs):
                return GitHubCheckResult(status="error", queries=qs, error="HTTP 403 rate limit")
            return GitHubCheckResult(status="clear", queries=qs)

        return _checker

    deps = CliDeps(github_checker_factory=fake_factory)

    rc_mature = main(
        [
            "check-github",
            "批量重命名工具",
            "--queries",
            "batch rename gui,批量重命名",
            "--no-llm",
            "--cache",
            str(tmp_path / "cache.json"),
            "--json",
        ],
        deps=deps,
    )
    assert rc_mature == 0
    out_mature = json.loads(capsys.readouterr().out)
    assert out_mature["status"] == "mature_found"
    assert out_mature["blocking_repos"][0]["full_name"] == "ilgnefz/once_power"

    rc_clear = main(
        [
            "check-github",
            "StartAllBack 任务栏图标顺序锁定器",
            "--queries",
            "StartAllBack taskbar order，任务栏 图标 顺序",
            "--no-llm",
            "--cache",
            str(tmp_path / "cache.json"),
            "--json",
        ],
        deps=deps,
    )
    assert rc_clear == 0
    out_clear = json.loads(capsys.readouterr().out)
    assert out_clear["status"] == "clear"

    # GitHub 检索异常时返回非零退出码（fail-closed）
    rc_err = main(
        [
            "check-github",
            "某点子",
            "--queries",
            "fail query",
            "--no-llm",
            "--cache",
            str(tmp_path / "cache.json"),
            "--json",
        ],
        deps=deps,
    )
    assert rc_err == 2
    out_err = json.loads(capsys.readouterr().out)
    assert out_err["status"] == "error"


def test_cli_sources_list_add_rejects_disallowed_and_tests_feed(
    tmp_path: Path, capsys
) -> None:
    cfg_path = tmp_path / "vibe-radar.json"

    # 1. list 默认源
    rc_list = main(["sources", "list", "--json"])
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert any(s["name"] == "obsidian_zh_ask" for s in listed["sources"])

    # 2. add 禁止平台应直接拒绝
    rc_bad = main(
        [
            "sources",
            "add",
            "--name",
            "bad_reddit",
            "--url",
            "https://www.reddit.com/r/SideProject/.rss",
            "--config",
            str(cfg_path),
        ]
    )
    assert rc_bad != 0
    capsys.readouterr()

    # 3. add 合规 Discourse RSS 成功写入配置文件
    rc_ok = main(
        [
            "sources",
            "add",
            "--name",
            "my_forum_qa",
            "--url",
            "https://forum.example.org/c/qa/12.rss",
            "--parser",
            "discourse",
            "--ask-only",
            "--note",
            "测试问答区",
            "--config",
            str(cfg_path),
        ]
    )
    assert rc_ok == 0
    add_stdout = capsys.readouterr().out
    assert "my_forum_qa" in add_stdout
    assert cfg_path.exists()

    # 4. test 试抓该源并展示真痛点与噪音预览
    sample_rss = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<rss><channel>"
        "<item><title>求推荐自动汇总 Excel 表格的本地工具</title>"
        "<link>https://forum.example.org/t/1</link>"
        "<description>联系 user@example.com</description></item>"
        "<item><title>v2.0.0 公开发布</title>"
        "<link>https://forum.example.org/t/2</link>"
        "<description>更新日志</description></item>"
        "</channel></rss>"
    ).encode("utf-8")

    deps = CliDeps(http_fetcher=lambda _url, _timeout: sample_rss)
    rc_test = main(
        [
            "sources",
            "test",
            "--name",
            "my_forum_qa",
            "--config",
            str(cfg_path),
            "--json",
        ],
        deps=deps,
    )
    assert rc_test == 0
    tested = json.loads(capsys.readouterr().out)
    assert tested["fetched_count"] == 2
    assert tested["qualified_pain_count"] == 1
    assert tested["noise_count"] == 1
    assert "[REDACTED_EMAIL]" in tested["preview"][0]["summary"]


def test_cli_leads_history_and_global_source_workflow(tmp_path: Path, capsys) -> None:
    state_dir = tmp_path / "state"
    leads_file = tmp_path / "leads.json"
    leads_file.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "source": "v2ex_qna",
                        "title": "求助：每周手工合并 20 张门店 Excel 报表对账太痛苦了",
                        "summary": "有没有本地小工具可以自动汇总 Excel 表格？",
                        "url": "https://www.v2ex.com/t/9001",
                        "engagement": 15,
                    },
                    {
                        "source": "appinn_ask_rss",
                        "title": "StartAllBack 下任务栏图标顺序重启后错乱，有办法固定吗？",
                        "summary": "每次重启 explorer 图标顺序全乱",
                        "url": "https://meta.appinn.net/t/9002",
                        "engagement": 6,
                    },
                    {
                        "source": "obsidian_zh_ask",
                        "title": "Insider 版本 v1.16.0 开始测试",
                        "summary": "发布说明",
                        "url": "https://forum-zh.obsidian.md/t/9003",
                        "engagement": 99,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8-sig",
    )

    # 1. 初次 leads 返回 2 条真痛点并剔除 1 条公告噪音
    rc1 = main(
        [
            "leads",
            "--input-leads",
            str(leads_file),
            "--state-dir",
            str(state_dir),
            "--date",
            "2026-12-24",
            "--json",
        ]
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["qualified_pain_count"] == 2
    assert out1["filtered_noise_count"] == 1
    assert out1["fresh_pain_count"] == 2

    # 2. 用 history record 写入已推荐方向与原帖 URL
    rc_rec = main(
        [
            "history",
            "record",
            "--state-dir",
            str(state_dir),
            "--date",
            "2026-12-24",
            "--topic-key",
            "excel_reconcile",
            "--title",
            "门店 Excel 报表对账工具",
            "--source-url",
            "https://www.v2ex.com/t/9001",
            "--json",
        ]
    )
    assert rc_rec == 0
    rec_out = json.loads(capsys.readouterr().out)
    assert rec_out["recorded_count"] == 1

    # 3. 再次执行 leads：应自动剔除已推 URL 并附带 recent_topics
    rc2 = main(
        [
            "leads",
            "--input-leads",
            str(leads_file),
            "--state-dir",
            str(state_dir),
            "--date",
            "2026-12-24",
            "--json",
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["seen_within_dedupe_count"] == 1
    assert out2["fresh_pain_count"] == 1
    assert [it["url"] for it in out2["leads"]] == ["https://meta.appinn.net/t/9002"]
    assert "门店 Excel 报表对账工具" in out2["recent_topics"]

    # 4. history list 与 prune 正常工作
    rc_list = main(["history", "list", "--state-dir", str(state_dir), "--date", "2026-12-24", "--json"])
    assert rc_list == 0
    list_out = json.loads(capsys.readouterr().out)
    assert list_out["count"] == 1

    rc_prune = main(
        [
            "history",
            "prune",
            "--state-dir",
            str(state_dir),
            "--date",
            "2027-03-01",
            "--retention-days",
            "30",
            "--json",
        ]
    )
    assert rc_prune == 0
    prune_out = json.loads(capsys.readouterr().out)
    assert prune_out["removed_count"] == 1
    assert prune_out["kept_count"] == 0


def test_cli_check_batch_supports_utf8_bom_json_and_exit_codes(tmp_path: Path, capsys) -> None:
    ideas_file = tmp_path / "ideas.json"
    # 模拟 Windows PowerShell 5.1 Out-File -Encoding UTF8 产生的 UTF-8 BOM
    ideas_file.write_text(
        json.dumps(
            [
                {"id": "rename", "title": "批量重命名", "queries": ["批量重命名", "batch rename"]},
                {"id": "niche", "title": "任务栏顺序锁定", "queries": ["StartAllBack taskbar order"]},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8-sig",
    )

    def fake_factory(_cache, _cfg, _sc):
        def _checker(qs: list[str], _d: date) -> GitHubCheckResult:
            if any("rename" in q.lower() for q in qs):
                return GitHubCheckResult(
                    status="mature_found",
                    queries=qs,
                    blocking_repos=[
                        GitHubRepoMatch(
                            "ilgnefz/once_power",
                            1138,
                            "https://github.com/ilgnefz/once_power",
                            pushed_at="2026-12-22T00:00:00Z",
                            size_kb=4200,
                        )
                    ],
                )
            return GitHubCheckResult(status="clear", queries=qs)

        return _checker

    rc = main(
        [
            "check-batch",
            "--file",
            str(ideas_file),
            "--state-dir",
            str(tmp_path / "state"),
            "--no-llm",
            "--json",
        ],
        deps=CliDeps(github_checker_factory=fake_factory),
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total"] == 2
    assert payload["mature_found_count"] == 1
    assert payload["clear_count"] == 1
    assert payload["results"][0]["blocking_repos"][0]["size_kb"] == 4200


def test_cli_export_skill_creates_self_contained_zero_path_runner(tmp_path: Path, capsys) -> None:
    dest = tmp_path / "exported-vibe-radar"
    rc = main(["export-skill", str(dest), "--json"])
    assert rc == 0
    exported = json.loads(capsys.readouterr().out)
    runner = Path(exported["runner"])
    assert (dest / "SKILL.md").is_file()
    assert runner.is_file()
    assert (dest / "scripts" / "lib" / "vibe_radar" / "cli.py").is_file()

    # 在清空 PYTHONPATH 且切换工作目录到外部空目录的隔离进程中直接运行导出脚本
    isolated_cwd = tmp_path / "fresh_workspace"
    isolated_cwd.mkdir()
    clean_env = dict(os.environ)
    clean_env.pop("PYTHONPATH", None)

    proc = subprocess.run(
        [sys.executable, str(runner), "--version"],
        cwd=str(isolated_cwd),
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "vibe-radar 0.2.0" in proc.stdout

    # 再验证导出脚本可直接执行 leads（零 PATH 依赖）
    sample_leads = isolated_cwd / "sample.json"
    sample_leads.write_text(
        json.dumps(
            [
                {
                    "source": "appinn_ask_rss",
                    "title": "求推荐本地离线 PDF 批量重命名与归类小工具",
                    "summary": "不想上传云端",
                    "url": "https://meta.appinn.net/t/topic/12345",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    proc_leads = subprocess.run(
        [
            sys.executable,
            str(runner),
            "leads",
            "--input-leads",
            str(sample_leads),
            "--state-dir",
            str(tmp_path / "iso_state"),
            "--json",
        ],
        cwd=str(isolated_cwd),
        env=clean_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_leads.returncode == 0, proc_leads.stderr
    leads_out = json.loads(proc_leads.stdout)
    assert leads_out["fresh_pain_count"] == 1
