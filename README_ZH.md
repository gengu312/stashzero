# StashZero

> **跨平台收藏夹的「收件箱清零（Inbox Zero）」工具 — 100% 免费开源（MIT）、本地优先、CLI + AI Agent Skill 双形态。**

[English README](README.md) · [架构设计](docs/ARCHITECTURE.md) · [输入连接器指南](docs/CONNECTORS.md) · [输出目标指南](docs/SINKS.md) · [手动快速批量清理指南](docs/MANUAL_CLEANUP_GUIDES.md)

---

## StashZero 解决什么问题？

日常收藏散落在 B站、X（Twitter）、小红书、GitHub Stars、浏览器书签、YouTube、知乎、抖音、本地导出的笔记/聊天存档以及相册截图中。大多数书签工具只是帮你**越囤越多**。

**StashZero** 将各平台收藏夹视作待处理的临时收件箱，提供一套**可重复、可验收、可自由选择「清理」或「只归纳不清理」**的安全流水线：

```text
元数据收割（增量台账 + 不可变原始快照备份）
  -> 跨平台 URL 归一化与实体/哈希去重
  -> 自动初筛（失效探测 / 领域分层过时判定 / 备忘录自动识别 / A-B-C-D 分桶）
  -> 人机协作细筛（批量确认、改桶、逐条勾选 keep_in_source 保留原平台备忘）
  -> 多模态内容提取（网页正文与配图本地化 / 视频字幕优先+本地ASR+关键帧 / GitHub 补全 / OCR）
  -> 可插拔知识库写入（Obsidian / 通用标准 Markdown / Notion / JSON / 第三方插件，严格保护手写笔记）
  -> 硬验收门禁 Verifier（缺文件、坏图、空转写、登录墙/反爬页一律阻断清理）
  -> 灵活安全清理（支持只归纳不清理、按平台/文件夹/条目选择性清理、默认 dry-run 预览）
```

---

## 核心特性与人性化设计

### 1. 四层全可插拔解耦架构
- **10 个内置输入连接器（Connectors）**：`local-folder`（通用只读本地目录）、`github-stars`、`browser-bookmarks`、`screenshots`、`bilibili`、`x`、`xiaohongshu`、`youtube`、`zhihu`、`douyin`，并支持通过 Python `entry_points` 挂载第三方插件。
- **多模态提取器（Extractors）**：
  - `web_article`：优先 `defuddle`，无工具时优雅降级为纯 Python HTML 转 Markdown，自动下载正文关键配图并过滤头像/图标/广告/1x1 像素。
  - `video`：`yt-dlp` 字幕优先 → 无字幕时下载纯音频并调用用户配置的本地 ASR 命令钩子 → **`finally` 立即删除临时音频** → 可选 `ffmpeg` 章节/场景变化关键帧截图（受上限保护）。
  - `github_repo`：自动识别直接仓库或 X/B站外链中的 GitHub 仓库，补全 Stars、活跃度、归档状态与 README 摘要。
  - `image_post` & `screenshots`：SHA-256 哈希去重 + 可配置本地 OCR / 视觉识别命令钩子。
- **4 个内置输出目标（Sinks，绝不锁死单一笔记软件）**：
  - `obsidian`：完全可配置目录结构、标准 YAML frontmatter、`[[wikilinks]]`、B 级专题聚合表防碎片化、`Actionable-Checklist.md` 按场景分组实操清单。
  - `markdown-folder`：零专有语法的标准相对路径 Markdown（适配 Logseq / Typora / VS Code / Git）。
  - `notion`：可选依赖 `stashzero[notion]`，官方 Notion REST API + `stashzero_id` 幂等写入。
  - `json`：结构化 JSONL 数据包，便于接入自定义脚本或下游工具。

### 2. 三级灵活清理控制（「只归纳不清理」&「备忘录保留」）
很多收藏（例如小红书的探店/菜谱清单、本地导出的备忘文章）平时仍会在原平台当作随身备忘录使用。StashZero 提供三层精细控制：
1. **平台级策略（`organize_only` / `ask` / `clean_verified`）**：可在配置中把某些平台设为 `organize_only`（只归纳进知识库、记录增量水位线，**绝不清理原平台**），或清理时直接传 `--organize-only` / `--sources` / `--exclude-sources`。
2. **文件夹级白名单（`--keep-folders` / `whitelist_folders`）**：例如 `Music`、`Keep Forever`、`备忘录`、`探店`，无论如何都不会被纳入清理。
3. **单条目级保留（`keep_in_source`）**：初筛会自动识别菜谱/探店/攻略/速查/备忘等条目并给出 `memo_hint`，审阅表（Markdown / CSV / JSON）中每条都可单独勾选 `keep_in_source: yes`（归纳进知识库，但保留在原平台）。

### 3. 面对几千条历史收藏也不焦虑
- **分批消化**：`export` 支持 `--limit 50`、`--since 2026-01-01`、`--folders "AI,Tech"`，按批轻松消化。
- **每次运行可读战报**：`stashzero report --run-id <id>` 输出本次整理统计（收割数、去重数、过时数、备忘保留数、已验收/可释放数）。
- **不可变原始快照与随时检索恢复**：每次收割前自动备份 `backups/<run_id>/raw_snapshot.jsonl`，随时可用 `stashzero snapshot search <关键词>` 找回任意曾归档或丢弃的链接。
- **用户手写区绝对安全**：所有 Markdown 笔记通过 `<!-- stashzero:begin --> ... <!-- stashzero:end -->` 隔离受管区与手写区，反复重跑绝不覆盖你的手动批注与自定义属性，且自动保留 `Actionable-Checklist.md` 中你手动打钩的 `[x]` 状态。

---

## 快速开始

### 1. 安装（需要 Python 3.12+ 与 `uv`）

```bash
uv sync
uv run stashzero --version
uv run sz doctor

# 安装为本机全局命令行工具（同时提供 stashzero 和短别名 sz）
uv tool install .
# 如需启用 Notion 可选依赖：
uv tool install ".[notion]"
```

### 2. 初始化配置与体检

```bash
stashzero init
# 编辑 ~/.config/stashzero/config.yaml，配置你的导出路径与知识库路径
stashzero doctor
stashzero plugins list
```

### 3. 完整 6 步工作流

```bash
# 1. 仅收割元数据（自动跳过已处理项 + 保存不可变原始快照）
stashzero export --sources local-folder,github-stars,browser-bookmarks --limit 50

# 2. 跨平台去重、失效与过时判定、备忘录识别、A/B/C/D 初筛
stashzero triage --run-id <run_id> --check-links

# 3. 导出审阅表 -> 勾选批准/调整分类/标记 keep_in_source -> 回填应用
stashzero review export --run-id <run_id> --format md
stashzero review apply --run-id <run_id> --file ~/.local/share/stashzero/runs/<run_id>/03_review.md

# 4. 多模态提取并写入知识库（支持同时写入多个 Sink）
stashzero ingest --run-id <run_id> --sinks obsidian,markdown-folder --keyframes --asr

# 5. 硬验收门禁（任何一项验收不通过均会返回非零状态码并阻断清理）
stashzero verify --run-id <run_id>

# 6. 安全清理（默认 dry-run 预览！）
# 方式 A：全部只归纳不清理
stashzero clean --run-id <run_id> --organize-only

# 方式 B：只清理指定平台，小红书等保持只归纳不清理，同时保护备忘文件夹
stashzero clean --run-id <run_id> --sources github-stars,bilibili --exclude-sources xiaohongshu --keep-folders "Music,备忘录,探店"

# 确认 dry-run 预览无误后，加 --apply 执行低风险自动清理 / 生成高风险手动批量清理清单
stashzero clean --run-id <run_id> --sources github-stars,bilibili --keep-folders "Music,备忘录,探店" --apply

# 生成整理战报 & 随时从原始快照检索找回
stashzero report --run-id <run_id>
stashzero snapshot search "关键词"
```

---

## 作为 AI Agent Skill 使用

仓库根目录已内置完整 `SKILL.md`（兼容 **OpenCode / Claude Code / Codex / Magpie**）。配置后可直接用自然语言对 Agent 说：
> 「帮我用 StashZero 整理本周的 B站、GitHub Stars 和小红书导出；小红书的探店文件夹只归纳不清理，其余已验收项等我确认后再清理。」

---

## 开源安全与合规红线

1. **绝不包含任何闭源/加密客户端解密或逆向代码**：不提供任何微信数据库解密、内存扫描或 Hook 代码；本地导出内容一律通过通用只读 `local-folder` 连接器接入。
2. **绝不提交个人路径、Cookie 或密钥**：运行状态、台账、快照均存放在 `~/.local/share/stashzero/`，提交前通过 `uv run python scripts/audit_privacy.py` 自动审计。
3. **严格尊重平台风控与用户数据安全**：小红书、抖音强制 `MANUAL_GUIDE` 或 `organize_only`；B站、知乎遇 `429`/`-412`/`-352`/`40362` 立即熔断停机；未通过 `Verifier` 的条目严禁清理。

---

## 开源协议

MIT License — 详见 [`LICENSE`](LICENSE)，永久免费开源。
