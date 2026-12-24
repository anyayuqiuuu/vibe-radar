"""GitHub 成熟项目拦截门禁测试：精度过滤、垃圾仓剔除、可配阈值、7 天缓存、代理透传与失败闭环。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from vibe_radar.config import GitHubGateConfig
from vibe_radar.github_gate import (
    check_idea_on_github,
    check_ideas_batch,
    evaluate_github_repos,
    make_github_maturity_checker,
    resolve_proxy_env,
)
from vibe_radar.models import GitHubCheckResult, GitHubRepoMatch


def test_evaluate_github_repos_exclusions_relevance_and_thresholds() -> None:
    run_day = date(2026, 12, 23)

    # 排除 awesome 列表、超长简介垃圾仓、已归档仓库；保留 15 星小项目但不拦截
    res_clear = evaluate_github_repos(
        ["batch rename gui"],
        {
            "batch rename gui": [
                {
                    "full_name": "someone/awesome-batch-rename",
                    "stars": 5000,
                    "updated_at": "2026-12-01T00:00:00Z",
                    "is_archived": False,
                    "description": "Curated list of batch rename tools",
                    "url": "https://github.com/someone/awesome-batch-rename",
                },
                {
                    "full_name": "spam/Some-Many-Books",
                    "stars": 27000,
                    "updated_at": "2026-12-22T00:00:00Z",
                    "is_archived": False,
                    "description": "batch rename keyword stuffed book dump",
                    "description_length": 50000,
                    "url": "https://github.com/spam/Some-Many-Books",
                },
                {
                    "full_name": "legacy/old-renamer",
                    "stars": 900,
                    "updated_at": "2020-01-01T00:00:00Z",
                    "is_archived": True,
                    "description": "Batch rename GUI tool",
                    "url": "https://github.com/legacy/old-renamer",
                },
                {
                    "full_name": "dev/mini-renamer",
                    "stars": 15,
                    "updated_at": "2026-12-20T00:00:00Z",
                    "is_archived": False,
                    "description": "Simple batch rename GUI",
                    "url": "https://github.com/dev/mini-renamer",
                },
            ]
        },
        run_day=run_day,
    )
    assert res_clear.status == "clear"
    assert [r.full_name for r in res_clear.top_related_repos] == ["dev/mini-renamer"]

    # 单泛词误撞不得拦截（QZoneExport 仅含“文件夹”不含“收藏夹”）
    res_single_token = evaluate_github_repos(
        ["文件夹 收藏夹"],
        {
            "文件夹 收藏夹": [
                {
                    "full_name": "ShunCai/QZoneExport",
                    "stars": 1961,
                    "updated_at": "2026-12-01T00:00:00Z",
                    "is_archived": False,
                    "description": "导出 QQ 空间日志与相册到本地文件夹",
                    "url": "https://github.com/ShunCai/QZoneExport",
                }
            ]
        },
        run_day=run_day,
    )
    assert res_single_token.status == "clear"

    # 自定义阈值：120★ 在默认 active_stars=100 时拦截，在 active_stars=200 时放行
    repo_data = {
        "file organizer": [
            {
                "full_name": "dev/local-archiver",
                "stars": 120,
                "updated_at": "2026-12-06T04:11:18Z",
                "is_archived": False,
                "description": "Windows local-first file organizer",
                "url": "https://github.com/dev/local-archiver",
            }
        ]
    }
    assert evaluate_github_repos(["file organizer"], repo_data, run_day=run_day).status == "mature_found"
    relaxed = GitHubGateConfig(min_stars=500, active_stars=200, active_days=365)
    assert (
        evaluate_github_repos(["file organizer"], repo_data, run_day=run_day, gate_config=relaxed).status
        == "clear"
    )


def test_evaluate_github_repos_fails_closed_when_errors_exist() -> None:
    res = evaluate_github_repos(
        ["taskbar icon order"],
        {"taskbar icon order": []},
        run_day=date(2026, 12, 23),
        errors=["taskbar icon order: HTTP 403 rate limit"],
    )
    assert res.status == "error"
    assert res.error and "403" in res.error


def test_github_cache_reuses_within_ttl_and_expires_after_ttl(tmp_path: Path) -> None:
    cache_path = tmp_path / "github_maturity_cache.json"
    calls: list[str] = []

    def fake_runner(query: str) -> list[dict]:
        calls.append(query)
        return [
            {
                "full_name": "dev/small-tool",
                "stars": 12,
                "updated_at": "2026-12-20T00:00:00Z",
                "is_archived": False,
                "description": "taskbar icon order helper",
                "url": "https://github.com/dev/small-tool",
            }
        ]

    checker = make_github_maturity_checker(
        cache_path=cache_path,
        gate_config=GitHubGateConfig(cache_ttl_days=7),
        query_runner=fake_runner,
        sleep_fn=lambda _s: None,
    )
    assert checker(["taskbar icon order"], date(2026, 12, 22)).status == "clear"
    assert checker(["taskbar icon order"], date(2026, 12, 25)).status == "clear"
    assert len(calls) == 1

    # 超过 7 天后重新拉取
    assert checker(["taskbar icon order"], date(2027, 1, 5)).status == "clear"
    assert len(calls) == 2


def test_resolve_proxy_env_propagates_windows_system_proxy() -> None:
    env_no_proxy = {"PATH": "C:\\Windows"}
    resolved = resolve_proxy_env(
        environ=env_no_proxy,
        getproxies_fn=lambda: {"http": "http://127.0.0.1:8080", "https": "http://127.0.0.1:8080"},
    )
    assert resolved["HTTP_PROXY"] == "http://127.0.0.1:8080"
    assert resolved["HTTPS_PROXY"] == "http://127.0.0.1:8080"

    # 若已显式配置代理，不覆盖
    env_with_proxy = {"HTTPS_PROXY": "http://127.0.0.1:9999"}
    kept = resolve_proxy_env(
        environ=env_with_proxy,
        getproxies_fn=lambda: {"http": "http://127.0.0.1:8080"},
    )
    assert kept["HTTPS_PROXY"] == "http://127.0.0.1:9999"
    assert "HTTP_PROXY" not in kept


def test_check_idea_on_github_runs_semantic_judge_and_fails_closed_on_judge_error() -> None:
    def collision_checker(queries: list[str], _d: date) -> GitHubCheckResult:
        return GitHubCheckResult(
            status="mature_found",
            queries=queries,
            blocking_repos=[
                GitHubRepoMatch(
                    full_name="Ferris-echo/FerrisPulse",
                    stars=270,
                    url="https://github.com/Ferris-echo/FerrisPulse",
                    description="Gaming mouse battery monitor in taskbar",
                )
            ],
        )

    # 语义复核判定非直接竞品 -> 放行为 clear 并记录 dismissed_by_judge
    verdict_clear = check_idea_on_github(
        "Win11 任务栏图标顺序锁定器",
        ["任务栏 图标", "taskbar icon order"],
        run_day=date(2026, 12, 23),
        checker=collision_checker,
        competitor_judge=lambda _cand, _repos: [],
    )
    assert verdict_clear["status"] == "clear"
    assert verdict_clear["dismissed_by_judge"][0]["full_name"] == "Ferris-echo/FerrisPulse"

    # 语义复核报错 -> 失败闭环，保留原始阻断仓
    def broken_judge(_cand, _repos):
        raise RuntimeError("LLM timeout")

    verdict_fail_closed = check_idea_on_github(
        "Win11 任务栏图标顺序锁定器",
        ["任务栏 图标", "taskbar icon order"],
        run_day=date(2026, 12, 23),
        checker=collision_checker,
        competitor_judge=broken_judge,
    )
    assert verdict_fail_closed["status"] == "mature_found"
    assert verdict_fail_closed["blocking_repos"][0]["full_name"] == "Ferris-echo/FerrisPulse"
    assert "LLM timeout" in str(verdict_fail_closed["judge_error"])


def test_pushed_at_size_kb_alternative_token_and_per_query_balanced_quota() -> None:
    run_day = date(2026, 12, 24)

    # 1. pushed_at 久远但 updated_at 很新的 150★ 僵尸仓不得判为活跃成熟
    # 2. size_kb < 5 的 README 空壳仓直接剔除
    # 3. "Listary alternative" 中 alternative 属于泛词，能命中仅含 Listary 的真实替代品
    res = evaluate_github_repos(
        ["Listary alternative", "空壳测试"],
        {
            "Listary alternative": [
                {
                    "full_name": "zombie/listary-old",
                    "stars": 150,
                    "pushed_at": "2020-02-21T00:00:00Z",
                    "updated_at": "2026-12-20T00:00:00Z",
                    "size_kb": 500,
                    "is_archived": False,
                    "description": "Old Listary launcher",
                    "url": "https://github.com/zombie/listary-old",
                },
                {
                    "full_name": "LingCore/WinShun",
                    "stars": 2371,
                    "pushed_at": "2026-12-23T00:00:00Z",
                    "updated_at": "2026-12-23T00:00:00Z",
                    "size_kb": 300994,
                    "is_archived": False,
                    "description": "Fast Windows file launcher like Listary",
                    "url": "https://github.com/LingCore/WinShun",
                },
            ],
            "空壳测试": [
                {
                    "full_name": "empty/vaporware",
                    "stars": 600,
                    "pushed_at": "2026-12-23T00:00:00Z",
                    "updated_at": "2026-12-23T00:00:00Z",
                    "size_kb": 3,
                    "is_archived": False,
                    "description": "空壳测试 README only",
                    "url": "https://github.com/empty/vaporware",
                }
            ],
        },
        run_day=run_day,
    )
    assert res.status == "mature_found"
    assert [r.full_name for r in res.blocking_repos] == ["LingCore/WinShun"]
    assert res.blocking_repos[0].pushed_at == "2026-12-23T00:00:00Z"
    assert res.blocking_repos[0].size_kb == 300994
    assert [r.full_name for r in res.top_related_repos] == ["zombie/listary-old"]

    # 按槽均衡配额：槽 1 有 10 个超高星无关仓，也不能挤出槽 2 的真实竞品
    noisy_slot = [
        {
            "full_name": f"noisy/repo-{i}",
            "stars": 9000 - i * 10,
            "pushed_at": "2026-12-20T00:00:00Z",
            "size_kb": 100,
            "is_archived": False,
            "description": "报告 生成 工具",
            "url": f"https://github.com/noisy/repo-{i}",
        }
        for i in range(10)
    ]
    english_slot = [
        {
            "full_name": "carboneio/carbone",
            "stars": 2163,
            "pushed_at": "2026-12-22T00:00:00Z",
            "size_kb": 5200,
            "is_archived": False,
            "description": "Fast open source report generator",
            "url": "https://github.com/carboneio/carbone",
        }
    ]
    balanced = evaluate_github_repos(
        ["报告 生成", "report generator"],
        {"报告 生成": noisy_slot, "report generator": english_slot},
        run_day=run_day,
        gate_config=GitHubGateConfig(max_blocking_repos=6, per_query_blocking_quota=3),
    )
    blocking_names = [r.full_name for r in balanced.blocking_repos]
    assert "carboneio/carbone" in blocking_names
    assert len(blocking_names) == 6


def test_checker_runs_all_slots_retries_rate_limit_and_invalidates_v1_cache(tmp_path: Path) -> None:
    cache_path = tmp_path / "github_maturity_cache.json"
    # 写入无 schema_version 的旧版 v1 缓存
    cache_path.write_text(
        '{"entries": {"批量重命名": {"query": "批量重命名", "cached_date": "2026-12-24", "repos": []}}}',
        encoding="utf-8",
    )

    calls: list[str] = []
    flaky_once = {"done": False}

    def runner(query: str) -> list[dict]:
        calls.append(query)
        if query == "batch rename" and not flaky_once["done"]:
            flaky_once["done"] = True
            raise RuntimeError("HTTP 403 secondary rate limit")
        if query == "批量重命名":
            return [
                {
                    "full_name": "ilgnefz/once_power",
                    "stars": 1138,
                    "pushed_at": "2026-12-22T00:00:00Z",
                    "size_kb": 4200,
                    "is_archived": False,
                    "description": "批量重命名工具",
                    "url": "https://github.com/ilgnefz/once_power",
                }
            ]
        return [
            {
                "full_name": "sun-jiao/flut-renamer",
                "stars": 837,
                "pushed_at": "2026-10-24T00:00:00Z",
                "size_kb": 3100,
                "is_archived": False,
                "description": "Cross-platform batch rename tool",
                "url": "https://github.com/sun-jiao/flut-renamer",
            }
        ]

    checker = make_github_maturity_checker(
        cache_path=cache_path,
        query_runner=runner,
        sleep_fn=lambda _s: None,
    )
    # 默认 short_circuit=False：即使第 1 槽已命中 1138★，仍必须完整跑完第 2 槽且 403 自动退避重试
    res = checker(["批量重命名", "batch rename"], date(2026, 12, 24))
    assert res.status == "mature_found"
    names = {r.full_name for r in res.blocking_repos}
    assert names == {"ilgnefz/once_power", "sun-jiao/flut-renamer"}
    # 旧版 v1 缓存自动失效，且第 2 槽重试 1 次
    assert calls == ["批量重命名", "batch rename", "batch rename"]


def test_check_ideas_batch_shares_cache_and_runs_batch_judge(tmp_path: Path) -> None:
    calls: list[str] = []

    def runner(query: str) -> list[dict]:
        calls.append(query)
        if "rename" in query.lower():
            return [
                {
                    "full_name": "ilgnefz/once_power",
                    "stars": 1138,
                    "pushed_at": "2026-12-22T00:00:00Z",
                    "size_kb": 4200,
                    "is_archived": False,
                    "description": "Batch rename tool",
                    "url": "https://github.com/ilgnefz/once_power",
                }
            ]
        return []

    checker = make_github_maturity_checker(
        cache_path=tmp_path / "batch_cache.json",
        query_runner=runner,
        sleep_fn=lambda _s: None,
    )
    report = check_ideas_batch(
        [
            {"id": "a", "title": "批量重命名器", "queries": ["batch rename"]},
            {"id": "b", "title": "侧车重命名器", "core_category_en": "batch rename", "niche_query": "xmp sidecar"},
            {"id": "c", "title": "独门窄工具", "queries": ["super niche workflow"]},
        ],
        run_day=date(2026, 12, 24),
        checker=checker,
        batch_competitor_judge=lambda pairs: {
            "a": list(pairs[0][1]),
            "b": [],  # 语义复核判定 once_power 不覆盖 xmp 侧车联动
        },
    )
    assert report["total"] == 3
    assert report["mature_found_count"] == 1
    assert report["clear_count"] == 2
    assert report["error_count"] == 0
    # "batch rename" 被 a 和 b 共享，只应查 1 次
    assert calls.count("batch rename") == 1
