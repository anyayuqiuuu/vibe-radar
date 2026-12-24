# Vibe Radar · 蓝海微工具商机雷达（CLI + 自包含 AI Skill）

> **零第三方依赖**（纯 Python 标准库）的蓝海微工具商机发现与 GitHub 红海核验引擎。既可以作为**自包含、零 PATH 依赖的 AI Skill** 一键挂载到 **WorkBuddy / Claude Code / Codex / Antigravity**（宿主 Agent 当大脑 + Vibe Radar 当确定性硬件，实现 `1 + 1 > 2`），也可以在终端/定时任务中独立运行。

---

## 为什么值得部署为 AI Skill？（1 + 1 > 2 分工）

直接裸问 AI 找商机或查竞品，通常会撞上三个硬伤：
1. **匿名查 GitHub 触发 403 限流**，英文/细分词常查不全，也缺少本地 7 天缓存与 `pushed_at`/`size_kb` 空壳仓核验；
2. **缺少稳定的垂直求助源与原帖溯源**，容易只复述热榜头条却漏掉真实求工具原帖；
3. **无跨对话记忆**，每次新对话都会在空白工作目录里重复推荐前几天说过的方向。

**Vibe Radar v0.2.0** 彻底拆开了「大脑」与「硬件」：
- **宿主 AI Agent = 大脑**：负责窄场景选题提炼、语义竞品终审、以及 GitHub 之外的官方/系统内置竞品排查（如 PowerToys、macOS 原生功能）；
- **Vibe Radar = 确定性硬件**：
  - `leads`：6 线程并发抓取 8 个合规垂直求助源（V2EX 问答/奇思妙想/最新、小众软件求助区、Obsidian 中文问答区、HN Ask HN、StackExchange SoftwareRecs、GitHub Help Wanted Issues），按痛点信号 + 互动热度对数加权 + 来源均衡配额排序，硬剔除版本公告/招聘/自荐/纯故障排查/股市量化噪音，并**自动剔除近 14 天已推过的原帖 URL**；
  - `check-batch` / `check-github`：一次调用跑全全部 **3 槽防逃逸检索词**（`limit=25`、`pushedAt` 真实提交活跃度、`size_kb >= 5` 空壳仓过滤、按槽均衡取样防中文噪音挤占、403/429 单次退避重试、7 天 v2 本地缓存、`gh` CLI 自动鉴权与 Windows 系统代理透传、严格 Fail-Closed）；
  - `history`：跨对话持久化保存在 `~/.vibe-radar/opportunity_history.json`，彻底解决 WorkBuddy / Claude Code 每次新建工作区导致失忆的问题。

---

## 一句话丢给你的 AI Agent 自动安装（推荐）

直接把下面这段话发给 **WorkBuddy / Claude Code / Codex / Antigravity**，Agent 会自动克隆仓库、导出零 PATH 依赖的独立 Skill 目录，并立刻跑一次验证：

```text
请帮我安装开源 AI Skill「Vibe Radar」：
1. 克隆 https://github.com/anyayuqiuuu/vibe-radar 到临时目录；
2. 用本机 Python 3.10+ 执行 `python scripts/run.py export-skill <你的技能目录>/vibe-radar --force`（如 ~/.workbuddy/skills/vibe-radar、~/.claude/skills/vibe-radar 或 ~/.agents/skills/vibe-radar），导出自包含零 PATH 依赖技能包；
3. 删除临时克隆目录，并运行一次导出的 `scripts/run.py --version` 验证可用；
4. 验证通过后，直接用 vibe-radar 帮我扫一下今天值得花 1–3 天做出来的蓝海微工具商机。
```

---

## 10 秒手动零配置安装为 AI Skill（无需 `pip install`，无需配 `PATH`）

前置要求：任意 Python **3.10+**；推荐登录 GitHub CLI（`gh auth login`）以获得零 403 高限额检索。

克隆仓库后执行一行导出命令，生成**完全自包含、零 PATH 依赖**的 Skill 文件夹（内含 `SKILL.md` + `scripts/run.py` + 纯标准库 `scripts/lib/vibe_radar/`）：

```bash
git clone https://github.com/anyayuqiuuu/vibe-radar.git
cd vibe-radar

# WorkBuddy
python scripts/run.py export-skill ~/.workbuddy/skills/vibe-radar --force

# Claude Code
python scripts/run.py export-skill ~/.claude/skills/vibe-radar --force

# Codex / Antigravity / 通用 .agents 规范
python scripts/run.py export-skill ~/.agents/skills/vibe-radar --force
```

> 导出后的技能目录不依赖原仓库、不依赖虚拟环境或系统 PATH，拷贝到任何装有 Python 3.10+ 的机器即可直接运行；也不需要填写 `OPENAI_API_KEY`（宿主 Agent 本身即大脑）。

挂载后直接用自然语言触发：
- 「帮我扫一下今天的蓝海小工具商机」
- 「查一下这个点子在 GitHub 上有没有成熟开源项目：Win11 任务栏图标顺序快照锁定器」
- 「帮我添加一个自定义 Discourse 求助板块到痛点监控源并测试」
- 「看一下我最近 14 天推荐过哪些商机」

---

## 独立终端 CLI 安装与用法

如果你希望在终端或定时任务里使用 `vibe-radar` 命令（无宿主 Agent 场景）：

```bash
pip install --no-build-isolation -e .
vibe-radar --version
```

> 不安装也可直接运行：`python scripts/run.py --help`。

### 常用命令速查

| 命令 | 定位 | 常用参数 |
| :--- | :--- | :--- |
| `vibe-radar leads --json` | **Agent 硬件 #1**：并发抓取垂直求助源、降噪、按互动排序并按 14 天历史 URL 避重 | `--limit 25`、`--days-dedupe 14`、`--include-seen`、`--state-dir`、`--input-leads` |
| `vibe-radar check-batch --file ideas.json --no-llm --json` | **Agent 硬件 #2**：批量核验多个点子的全 3 槽 GitHub 红海程度（共享 7 天缓存与 `gh` 鉴权） | `--file <path\|->`、`--no-llm`、`--cache`、`--state-dir` |
| `vibe-radar check-github "<点子>"` | 单点查重（全 3 槽、`pushed_at`、`size_kb`、Fail-Closed） | `--queries "中文词,english,细分词"`、`--pain`、`--no-llm`、`--json` |
| `vibe-radar history list\|record\|prune` | **Agent 硬件 #3**：查看、写入或清理 14 天跨对话推荐记忆 | `--days 14`、`--file`、`--topic-key`、`--title`、`--source-url` |
| `vibe-radar sources list\|add\|test` | 查看、全局/本地添加或试抓公开合规数据源 | `--global`、`--name`、`--url`、`--parser`、`--ask-only`、`--limit 5` |
| `vibe-radar export-skill <dest>` | 导出自包含、零 PATH 依赖的独立 Skill 目录 | `--force`、`--json` |
| `vibe-radar scan` | 终端/定时任务全自动扫描并生成 Markdown + JSON 报告 | `--config`、`--out`、`--no-llm`、`--model`、`--days-dedupe`、`--json` |
| `vibe-radar init` | 在当前目录生成 `vibe-radar.json` 与 `.env.example` | `--dir`、`--force` |

### 独立运行 `scan` 时开启 LLM 窄场景提炼

复制 `.env.example` 为 `.env` 并填入任意 OpenAI 兼容接口（支持 DeepSeek、硅基流动、OpenAI、本地 Ollama）：

```dotenv
OPENAI_API_KEY=sk-your-key
OPENAI_BASE_URL=https://api.deepseek.com/v1
OPENAI_MODEL=deepseek-chat
# 可选：若本机已登录 gh CLI 可留空自动复用鉴权
GITHUB_TOKEN=
```

> 当配置了 LLM 但调用失败时，v0.2.0 会自动重试 1 次；若仍失败，按宁缺毋滥原则诚实标记 `status="degraded"` 并输出当日 Top 5 高相关原始求助链接，绝不静默降级为泛模板凑数。

---

## 持久化状态目录（跨对话共享）

`leads`、`check-github`、`check-batch`、`history` 和 `sources add --global` 默认共享 `~/.vibe-radar/`（可通过 `--state-dir` 或环境变量 `VIBE_RADAR_STATE_DIR` 覆盖）：
- `opportunity_history.json` — 14 天去重与 30 天保留窗口的推荐历史（含 `topic_key`、`source_urls`、`backup_titles`）
- `github_maturity_cache.json` — 7 天 v2 结构化缓存（含 `pushed_at` 与 `size_kb`）
- `vibe-radar.json` — 全局自定义监控源与 GitHub 阈值配置

---

## 合规边界与 Discourse 避坑提示

1. **合规红线**：仅支持合法公开 RSS / Discourse / 官方开放 API（V2EX、HN Algolia、StackExchange、GitHub）；内置域拦截自动拒绝 Reddit、Product Hunt GraphQL、小红书、知乎与微信采集；严格排除股市、量化、币圈合约与投资建议内容。
2. **Discourse 分类 ID 避坑**：Discourse 路由按末尾数字分类 ID 解析，而不是按路径里的英文别名（例如 Obsidian 中文论坛 `c/questions/5.rss` 是版本公告区，`c/6.rss` 才是问答区）。每次 `sources add` 后请立即执行 `sources test --name <slug> --limit 5` 确认预览条目标记为 `[PAIN ]`。

---

## 离线单元测试

```bash
python -m pytest -v
```

示例脱敏报告见：[examples/sample-report.md](examples/sample-report.md)。
