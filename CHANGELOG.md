# Changelog

## 0.3.0 - 2026-12-27

首个以“本地工具优先”为验收中心的 0.3 系列版本。报告的结构、排版、页数、页码、题注、占位符和元数据由本机工具完成；模型只负责可选的大纲规划和正文写作。

### Added

- `labreport capabilities --json`：一次返回版本、可用命令、默认样式、`style_presets`、`outline.layout` 字段、`check-report` 命令和自动发现的 LibreOffice Kit/soffice 路径。
- `labreport finalize`：本地一条命令完成 `compose → validate → build → check-report`，读取 `outline.json` 的 `layout`/`style`，返回结构化 `ok`、页数、`issues`、`warnings`、`unresolved`。
- `contexts/<id>.compact.json`：给宿主 Agent 的精简上下文；同一 H1 下的多个 H2 合并为一个写作单元（`subheadings`）。
- `outline.layout` 与字符预算：`min_body_pages` / `max_body_pages` / `target_body_pages` / `cover_pages` / `numbering` / `h1_page_break`；`check-sections` 会返回 `char_counts` 与 `over_budget`。
- `check-report` 自动发现 Kit，并修复 Windows 下临时目录清理被 safe-delete 钩子拦截的问题；不依赖 Microsoft Word COM。
- `tests/test_workflow_optimization.py`：覆盖 capabilities、合并章节、compact 上下文/material_facts、预算和 finalize。

### Changed

- 版本号统一为 `0.3.0`；包状态从 Alpha 提升为 Beta。
- README 以本地工具优势为主：`capabilities`、`ingest`、`schema`/`validate`、`compose`/`finalize`、`check-report`、本地缓存和用量日志；不把模型建议当作结构和版式验收。0.2.6 引入的 `finalize`、compact 上下文、合并章节、预算和自动发现 Kit 说明继续保留在 `README.md`、`docs/draft.md`、`docs/check-report.md` 与 `skills/labreport/SKILL.md`。

## 0.2.6 - 2026-12-27

- 增加 `capabilities`、`finalize`、compact context、`subheadings`、`outline.layout`/budget 和 `check-report` 自动 Kit 发现。
- 分节写作步骤减少；`check-report` 一次性返回页数、格式、题注/引用、占位符、样式和元数据检查结果。
- 新增工作流优化测试。

## 0.2.5 - 2026-12-27

- 集成 `check-report`；支持页数（LibreOffice Kit / soffice，可选 PDF extra）、页码、标题、题注/引用、编号、占位符、样式、图表数量和元数据检查。
- 补齐 `.gitignore`、表格/图片/来源脱敏、DOCX 元数据清理、上下文哈希和 stale 检测、COM 进程只清理自身进程。

## 0.2.0 - 0.2.4

- 建立材料到报告的双入口管线：`ingest`、`outline/plan`、`contexts`、`write`、`compose`；响应缓存、用量日志、断点续跑和隐私脱敏。
- 支持图片图注上下文/可选 `--vision`；旧版 Office 格式转换；扫描 PDF 的 RapidOCR/Tesseract 回退；默认不生成封面、缺数据不写占位符等写作约束。
