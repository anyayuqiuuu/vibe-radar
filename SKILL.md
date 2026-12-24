---
name: vibe-radar
description: Discover verified 1-3 day blue-ocean micro-tool opportunities ("扫今日蓝海商机"), verify whether a product idea already has mature open-source rivals on GitHub ("查 GitHub 红海/竞品"), or manage pain-point feeds and 14-day recommendation history ("管理痛点源/推荐历史").
---

# Vibe Radar

Split the work cleanly: **you are the brain** (narrow-slice framing, semantic competitor review, non-GitHub rival checks); **the bundled runner is the deterministic hardware** (vertical Q&A feeds, zero-403 full-3-slot GitHub gate with 7-day cache, and 14-day cross-session memory).

## Bundled Zero-PATH Runner

Resolve `<SKILL_DIR>` from the directory containing this `SKILL.md` and invoke:

```bash
python "<SKILL_DIR>/scripts/run.py" <subcommand> ...
```

Use `python3` if `python` is unavailable. The runner is pure Python stdlib (no `pip install`, no `PATH` lookup, no `OPENAI_API_KEY` required) and persists 14-day history, 7-day GitHub cache, and global custom sources in `~/.vibe-radar` across sessions.

Pick the branch that matches the user's request and complete every step in that branch.

## Branch 1: Daily blue-ocean micro-tool scan

Trigger: user asks to scan today's pain points, micro-tool ideas, or blue-ocean opportunities.

1. Pull fresh vertical community pain leads and 14-day memory in one call:
   ```bash
   python "<SKILL_DIR>/scripts/run.py" leads --json
   ```
   Inspect `leads`, `recent_topics`, `seen_within_dedupe_count`, and `fetch_errors`.
2. If your environment has live web search, optionally supplement vertical leads with fresh public signals (product launches, developer pain threads). Every web-sourced candidate must include at least one verbatim source URL and stay distinct from `recent_topics`.
3. Synthesize 4–7 **narrow-slice** 1–3 day micro-tool candidates (concrete single workflows, never broad red-ocean catch-alls). For each candidate, keep verbatim `source_urls`, assign a snake_case `id`, and author **3 anti-evasion GitHub queries**:
   - `core_category_zh`: 1–2 base Chinese category words (omit narrowing adjectives like "极简" or "多窗口").
   - `core_category_en`: 2 base English category words or `<rival> alternative`.
   - `niche_query`: 2–3 specific workflow words.
4. Batch-verify every candidate in one hardware call. Write a temporary JSON array `[{"id": "...", "title": "...", "pain": "...", "queries": ["<zh>", "<en>", "<niche>"]}, ...]` and run:
   ```bash
   python "<SKILL_DIR>/scripts/run.py" check-batch --file "<tmp_ideas.json>" --no-llm --json
   ```
   The runner checks all 3 query slots per idea (`limit=25`, `pushed_at`, `size_kb`, balanced per-query quota, 7-day cache) via authenticated `gh` CLI when logged in.
5. Perform **semantic + non-GitHub review** on every result (strict **fail-closed**):
   - `status == "mature_found"`: inspect `blocking_repos` (`stars`, `pushed_at`, `size_kb`, `description`, `matched_query`). Dismiss only obvious keyword collisions, empty/README-only shells, or long-abandoned repos; keep genuine open-source rivals blocked (or narrow the idea to a concrete uncovered workflow seam).
   - `status == "error"`: label **unverified**; exclude from recommendations.
   - Surviving `clear` candidates: check **non-GitHub / OS built-in / dominant free official rivals** (e.g., PowerToys, OS built-ins, native IDE/browser features, dominant freeware) before recommending.
6. Persist today's final recommended picks (1 primary + up to 2 backups, with verbatim `source_urls`) via a JSON file `[{"topic_key": "...", "title": "...", "source_urls": ["..."], "backup_titles": [...], "score": 20}]`:
   ```bash
   python "<SKILL_DIR>/scripts/run.py" history record --file "<tmp_picked.json>" --json
   ```
   Present the Chinese digest: primary + backups (verbatim source URLs, GitHub check evidence, non-GitHub rival check, target buyers, 1–3 day MVP, monetization, risks), blocked red-ocean directions with top `blocking_repos`, unverified candidates, and any `fetch_errors`.

**Completion criterion:** `leads` ran; every candidate passed through `check-batch` across all 3 anti-evasion slots; every recommended idea carries verbatim source URL(s), verified GitHub clearance, and a non-GitHub rival check; all blocked and unverified candidates are disclosed; final picks are saved via `history record`.

## Branch 2: One-shot GitHub red-ocean check

Trigger: user asks whether a specific tool idea already has mature open-source projects on GitHub.

1. Construct **3 anti-evasion queries** using base category words (no narrowing adjectives): `core_category_zh`, `core_category_en`, and `niche_query`.
2. Run the hardware gate:
   ```bash
   python "<SKILL_DIR>/scripts/run.py" check-github "<idea>" --queries "<zh>,<en>,<niche>" --no-llm --json
   ```
3. Perform **semantic + non-GitHub review** (strict **fail-closed**):
   - Inspect every repo in `blocking_repos` and `top_related_repos` (`stars`, `pushed_at`, `size_kb`, `description`, `matched_query`, `url`). Separate genuine rivals from keyword collisions or empty/abandoned shells.
   - Check **non-GitHub / OS built-in official rivals** (e.g., Microsoft PowerToys, macOS Shortcuts, built-in IDE/browser tools).
   - Treat `status == "error"` (exit code `2`) strictly as **unverified** and advise signing into `gh` CLI or setting `GITHUB_TOKEN` before deciding.
4. Deliver a clear skip / narrow-pivot / build verdict in Chinese citing verified `stars`, `pushed_at`, `size_kb`, and URLs, plus 1–2 concrete uncovered narrow workflows if any real gap remains.

**Completion criterion:** All 3 anti-evasion query slots ran via `check-github`, every blocking/related repo is cited with verified `stars` and `pushed_at`, non-GitHub rivals were checked, and any `error` status is reported as unverified.

## Branch 3: Manage public sources or 14-day history

Trigger: user asks to list/add/test pain-point feeds, or inspect/prune 14-day recommendation memory.

- **List sources:** `python "<SKILL_DIR>/scripts/run.py" sources list --json`
- **Add a compliant feed (persisted globally across workspaces):**
  ```bash
  python "<SKILL_DIR>/scripts/run.py" sources add --global --name <slug> --url <https_url> --parser <rss|discourse|v2ex|hacker_news|github_issues|stackexchange> [--ask-only] --note "<note>"
  ```
  Compliance boundary: lawful public RSS and official open APIs only; stock/quant/investment tools are out of scope.
- **Dry-test immediately after adding:**
  ```bash
  python "<SKILL_DIR>/scripts/run.py" sources test --name <slug> --limit 5
  ```
  Discourse gotcha: routes resolve by trailing numeric category ID, not URL slug (e.g., Obsidian ZH Q&A is `/c/6.rss`, while `/c/questions/5.rss` returns release notes). Confirm preview items are `[PAIN ]` Q&A threads before keeping the feed.
- **Inspect or prune 14-day memory:** `history list --days 14 --json` or `history prune --retention-days 30 --json`.

**Completion criterion:** Added source is saved globally and verified via `sources test` to yield `[PAIN ]` items, or the requested history query/prune result is reported.
