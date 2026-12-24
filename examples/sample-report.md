<!-- 本示例展示 Vibe Radar v0.2.0「宿主 AI Agent 当大脑 + Vibe Radar 当硬件」的标准输出结构（基于公开社区真实帖子与公开 GitHub 仓库数据脱敏整理） -->

# Vibe Radar · 每日蓝海商机雷达示例（v0.2.0）

- **工作流**：`leads --json`（8 个合规公开源并发抓取 + 降噪 + 14 天 URL 避重）→ 宿主 Agent 提炼窄切口 → `check-batch --no-llm --json`（全 3 槽防逃逸查重，含 `pushed_at` 与 `size_kb`）→ 宿主语义终审 + 非 GitHub 竞品排查 → `history record`
- **痛点筛查**：抓取 **158** 条公开帖子 → 过滤公告/招聘/自荐/纯故障排查噪音后保留 **24** 条合格真实痛点
- **GitHub 红海拦截**：本轮拦截已有成熟开源项目的方向 **7** 个，无未核验失败项

---

## 今日主推：Obsidian Bases 金额千分位 + 人民币大写自定义函数插件

- **原帖溯源**：https://forum-zh.obsidian.md/t/topic/63430
- **GitHub 三槽核验（`clear`）**：3 槽检索均无 `>=100★` 活跃或 `>=300★` 直接竞品；最接近仅通用转换库（`1★–2★`），Bases 周边高星仓为视图布局插件，与金额函数无关。
- **非 GitHub 竞品复核**：Obsidian 官方 Bases 尚无内置人民币大写函数，社区插件市场无对应插件。
- **1–3 天 MVP 方案**：实现 `rmbUpper()` / `thousands()` 两个自定义函数，覆盖角分、零、整、负数与常见数值格式，附示例 `.base` 模板。
- **变现与风险**：免费引流或轻量买断；需注意未公开 API 随版本变动的兼容风险。

## 备选方向

1. **macOS 微信 / 企业微信数据目录外置迁移与冷文件归档**（原帖：https://meta.appinn.net/t/topic/98342 ，高互动痛点）
   - GitHub 核验：仅见 `30★` 单纯迁移工具；检索命中的高星同名仓已通过 `size_kb = 0` 识别为空壳仓，另有聊天导出工具不覆盖目录分层。
   - 收窄边界：聚焦「一键外置软链迁移 + 按未访问天数冷归档大附件 + 校验与回滚」，避开不可行的文件系统透明拦截。
2. **Obsidian iCloud 同步 conflict 冲突文件对比合并清理插件**（原帖：https://forum-zh.obsidian.md/t/topic/63669 ）
   - GitHub 核验：相关冲突清理插件仅 `0★–1★`；需自行二次验证真实需求强度。

---

## 已自动拦截的红海方向（避坑清单）

| 方向 | 原帖 | GitHub 成熟开源竞品（星标 / 最近提交） | 非 GitHub 对手 |
| :--- | :--- | :--- | :--- |
| Win11 任务栏网速/性能监控 | https://softwarerecs.stackexchange.com/questions/85224 | `zhongyang219/TrafficMonitor`（47k+★） | PowerToys、Windhawk |
| Vue / SPA 网站克隆归档 | https://meta.appinn.net/t/topic/98807 | `ArchiveBox/ArchiveBox`（29k+★）、`gildas-lormeau/SingleFile`（23k+★） | Wayback Machine、HTTrack |
| 截图贴图 + OCR + 翻译 | https://meta.appinn.net/t/topic/99445 | `ShareX/ShareX`（42k+★）、`flameshot-org/flameshot`（32k+★） | PixPin、Snipaste、PowerToys |
| 银行 PDF 对账单转表格 | https://softwarerecs.stackexchange.com/questions/7322 | `benjamin-awd/monopoly`（444★）、`kedder/ofxstatement`（369★） | 银行官方导出 |
| Listary 收藏夹替代工具 | https://meta.appinn.net/t/topic/97951 | `indiff/qttabbar`（5k+★）、`LingCore/WinShun`（2.3k+★） | Listary、Quick Access Popup |
| 安卓免截图屏幕取字 | https://meta.appinn.net/t/topic/99762 | `ciddwd/overlay-translator`（1.6k+★）、`woijfwefw/ScreenMemo`（119★） | 系统内置识屏、Google Lens |
| 公司报告模板自动化填充 | https://meta.appinn.net/t/topic/96853 | `open-xml-templating/docxtemplater`（3.6k+★）、`jgm/pandoc`（47k+★） | Office / WPS 邮件合并 |

> 本次最终推荐的 `topic_key` 与原帖 URL 已写入 `~/.vibe-radar/opportunity_history.json`，后续 14 天内新开对话重扫将自动避重。
