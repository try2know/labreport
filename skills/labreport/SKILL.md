---
name: labreport
description: 从 PDF、DOCX、PPTX、图片和代码等材料生成省 token、不暗中伪造数据的中文实验报告。本地 Python 负责解析、OCR、提取图片图注与上下文、检索上下文包、Schema 校验、合成与 DOCX 排版；Agent 用 capabilities 查询环境、读取 compact context 写 sections/<id>.json，并用一次 finalize（compose+build+check-report）完成验收。适用于课程实验、课程设计与实训报告。
---

# LabReport 材料到报告（薄 Skill 前端）

## 核心分工与硬规则

- **本地脚本（0 LLM token）**：读取文件、提取正文/表格、扫描页 OCR、提取图片及其图注/前后文、筛选相关原文与图片、生成上下文包、校验小节、合成 `report.json`、排版 DOCX、统计页数并做结构/样式检查。
- **你（宿主 Agent）只做三件事**：用 `capabilities` 查询环境；必要时精简 `outline.json`；逐单元读取 `contexts/<id>.compact.json` 并写 `sections/<id>.json`；最后跑一次 `finalize`。
- **禁止读 `labreport/` 项目源码、禁止探测 Office/Kit 路径、禁止使用 Microsoft Word/COM**：默认样式、命令、Kit 路径、页数来源全部由 `python -m labreport capabilities --json` 给出。也不要运行 `office-export-pdf` 之类的技能。
- **禁止把渲染/看图当常规验收**：`finalize` 内置的 `check-report` 是唯一验收依据。`check-report` 返回 `ok=true` 且 `issues=[]` 就结束，**不要再渲染 PDF、不要读页面图、不要用 Word 查页数**。只有 `issues` 明确点名版面问题且必须目视确认时，才允许查看对应页，最多 2 页。
- **绝不**通读原始材料大目录、`blocks.json`、`extracted/` 缓存、全部 `contexts/*.json`，或生成 digest 文件。只读 `brief.json`（含 `material_facts`）、`outline.json` 和当前单元的 `contexts/<id>.compact.json`。
- **不在正文留缺失占位，也不编造“本人实测”**：缺本人实测数据、截图或参数时，`blocks` 中不要写 `【待补充…】`、`【待填写】`、“请用户补充”等字样。改用基于材料、指导书示例或一般原理的描述性表述（预期现象、判定标准、操作要点、原因分析，或注明“按实验要求/参考示例/预期结果”）把内容写完整；缺失的真实数据写入 `unresolved_questions`（不进正文），由你在对话中汇总告知用户。只有用户明确要“演示草稿”时才可写模拟值并显著标注“演示数据/非实测”。
- **心得由你代写**：实验心得/总结体会直接以完成实验的学生第一人称口吻写自然、具体的心得（对原理与流程的理解、容易出错的环节与原因、解决思路与收获），结合本实验具体内容；不写让用户填心得的占位，不编造过于具体的虚构事故或他人评价。
- **绝不默认运行用户项目或安装依赖截图**：用户明确要求代跑代码时再单独处理；不要把重新运行程序/截图当常规步骤。
- **排版问题不触发正文重生**：字体、字号、行距、封面、表格宽度、分页只改本地样式/`outline.json` 的 `style`/`layout` 或对应 JSON 字段，再 `finalize`；不要为此重写正文。
- **步骤预算**：整个流程目标 ≤55–60 步。plan 之后不做环境探测；`finalize` 的 `ok=true` 即收尾；每个小节最多 2 次修正；`finalize` 最多跑 2 次。

## 0. 环境查询（只做一次）

```bash
python -m labreport --version
python -m labreport capabilities --json
```

从返回的 JSON 直接取用：`style_defaults`、`style_presets`、`check_report.command`、`page_count`（node/kit 路径）、`outline.layout_fields`、`prohibited`。**不要**为了确认默认字体/封面/页码去读项目源码。

若提示没有 `labreport` 模块，先向用户确认本地仓库位置，经同意后再安装（不要自行克隆陌生仓库）：

```bash
cd "REPO_PATH"
python -m pip install -e .
# 需要解析 PDF 时安装 PDF extra（也可合并为 .[pdf,pptx]）：
python -m pip install -e ".[pdf]"
```

扫描 PDF 需要本地 OCR：默认后端 RapidOCR（`.[ocr]` extra，纯本地、自带中英文模型），失败时回退 Tesseract（若有）。两者都不可用且任务页未识别时，按第 2 步处理。

下文命令中的 `"MATERIAL_DIR"`、`"WORK_DIR"`、`"OUT_JSON"`、`"OUT_DOCX"` 都是占位符，执行前替换成实际路径。

## 1. 零模型 token 完成本地准备

```bash
python -m labreport draft "MATERIAL_DIR" --workdir "WORK_DIR" --local-outline --plan-only
```

这条命令不调用模型，生成：

- `brief.json`：角色清单、格式线索、要求摘录、`figure_overview`，以及 `material_facts`（`data_previews` 数据/日志预览、`code_outline` 函数/常量/import 大纲、`template_fields` 封面占位符）。**参数、环境、数据样例优先从这里读，不要逐个打开原始 CSV/日志/源码/封面。**
- `outline.json`：本地标题大纲。多章文档中同一 H1 下的多个 H2 会合并为一个写作单元（带 `subheadings`），并默认写入 `layout.h1_page_break=false`；已有大纲默认不覆盖。
- `contexts/<id>.compact.json`：**你只读这个紧凑上下文**（含 `headings`、`subheadings`、`goal`、`material_excerpts`、`figures`、`allowed_asset_paths`、`user_facts` 等）；`contexts/<id>.json` 是完整版，仅在需要额外字段时再读。
- `assets.json`、`student.json`、`facts.md`、`asset_notes.md`：同前；学籍信息只在本地合并。

如果工作目录已存在，说明可能是续跑：**不要加 `--force-outline`**，先检查现有 `outline.json` 和已完成的小节。

## 2. 检查来源与封面信息

```bash
python -m labreport check-sections --workdir "WORK_DIR" --json
```

有缺失/未通过项时退出码为 `1` 是正常的，stdout 仍是 JSON。

- `source_issues` 非空：任务/评分 PDF 有扫描页没识别出文字，或某 PDF 完全没抽出文字。**暂停写作并告知用户具体文件页码**，请用户安装 RapidOCR（`pip install -e ".[ocr]"`）、提供文字版，或明确同意忽略。只有用户明确同意后，`finalize` 才可加 `--allow-incomplete-sources`。
- `warnings` 非空（旧版 `.doc/.ppt` 转换失败、解析异常）：**非阻断**，流程可继续，但必须在对话中告知用户哪些文件没读出来、原因、建议另存为 `.docx/.pptx`（或文字型 `.pdf`）或安装 Office，以及“文档损坏/加密/扫描件时可能只能提取空内容，继续生成可能得到空白或缺少依据的报告”。写作时不能假装读过这些失败文件。
- `student.json`：默认不生成封面。用户给了封面模板时，把路径写进 `student.json.cover`（或 `outline.json.cover`），`finalize` 会在本地填入非空学籍信息。**学籍信息不要写进小节 JSON，也不要在对话中复述。**

## 3. 按需精简大纲与样式（可跳过）

只读 `brief.json` 与 `outline.json`。若老师要求与本地标题大纲一致，**直接跳到第 4 步，零修改最省 token**。

需要调整时编辑 `WORK_DIR/outline.json`：

- `meta.report_title` 非空；`meta` 不放个人学籍（放 `student.json`）。
- `requirements`：`[{"id":"r1","text":"...","source_ids":[]}]`（可空）。
- `sections` 是非空数组，每项：
  ```json
  {
    "id": "s001",
    "headings": [{"level": 1, "text": "5 实验结果与分析"}],
    "subheadings": [
      {"level": 2, "text": "5.1 规模变化与复杂度趋势"},
      {"level": 2, "text": "5.2 成功与失败查找的差异"}
    ],
    "goal": "本章要覆盖的子节与证据",
    "context_queries": ["5 实验结果与分析", "5.1 规模变化与复杂度趋势"],
    "requirement_ids": ["r1"]
  }
  ```
  `subheadings` 可选：存在时该单元是“合并章节”，写作时必须在 `blocks` 中用 `h2/h3` 块原样写出这些子标题；不存在时沿用旧规则（每节一个标题，blocks 里不写标题）。
- `layout`（建议显式写全，`finalize` 会自动读取）：
  ```json
  {
    "min_body_pages": 6,
    "max_body_pages": 10,
    "target_body_pages": 9,
    "cover_pages": 1,
    "numbering": "global",
    "h1_page_break": false
  }
  ```
  没有页数要求时省略 `min_body_pages`/`max_body_pages`；无封面时 `cover_pages` 为 `0`。`h1_page_break=false` 让各章连续排版，避免每章另起一页导致超页。
- `style`：任务书若要求正文 12pt、1.5 倍行距、首行缩进 24pt、H1 16 / H2 14 / H3 12，直接把 `capabilities.style_presets.cn_report_12pt` 的字段写入 `outline.json.style`（写一次即可，`finalize`/`check-report` 自动用它，不必在命令行重复 `--body-size` 等参数）。
- 修改后运行一次重建上下文（仍 0 token）：
  ```bash
  python -m labreport context --workdir "WORK_DIR"
  ```

## 4. 逐单元读取紧凑上下文并写文件

先跑 `check-sections --json` 得到 `missing` 与 `invalid`，只处理这些 ID；已 `valid` 的小节不要重写。

对每个待写单元：

1. **只读取** `WORK_DIR/contexts/<id>.compact.json`（不要读完整版或全部 contexts，不要把内容复述到聊天里）。
   - 若 `subheadings` 存在：必须在 `blocks` 中按声明顺序用 `h2`/`h3` 块原样写出这些子标题；可自由穿插 `p`/`table`/`figure`/`code` 等。
   - 先看 `figures`：这是与本节相关的公开图片及图注/上下文。**默认只读文字**；只有图片与本节直接相关且图注信息不足时，才用图像查看工具打开 1～2 张本地图片（`WORK_DIR/<figure.path>`）。不要逐张或全量看图。
   - 图片里的命令、端口、IP、拓扑和示例输出可引用，但要注明是“实验指导书/任务材料中的示例或要求”；**图片中他人的运行结果不能写成自己的实测结果**，自己的实测数据缺失时用描述性预期/示例表述并记入 `unresolved_questions`。
2. 用文件写入工具创建 `WORK_DIR/sections/<id>.json`（不要在回复里输出 JSON）：

```json
{
  "blocks": [
    {"type": "h2", "text": "5.1 规模变化与复杂度趋势"},
    {"type": "p", "text": "正文段落，支持 **加粗** 和 `行内代码`。"},
    {
      "type": "table",
      "caption": "表 1 实测数据",
      "headers": ["项目", "数值"],
      "rows": [["规模", "1000"]],
      "widths": [7.0, 7.0]
    }
  ],
  "provenance": {
    "mode": "user_data",
    "source_block_ids": ["blk_00003"],
    "notes": "数据来自用户提供的实测记录"
  },
  "unresolved_questions": []
}
```

块规则：

- 没有 `subheadings` 时，`blocks` 只能是 `p`、`plain`、`ref`、`bullets`、`table`、`figure`、`code`，不能出现 `h1/h2/h3` 或 `pagebreak`。有 `subheadings` 时允许且必须用 `h2/h3` 写出声明过的子标题；仍禁止 `h1` 和 `pagebreak`。
- `p`/`plain`/`ref`/`code` 必填 `text`；`bullets` 必填 `items`；`table` 必填 `headers`、`rows`，可选 `caption`、`widths`，每行列数等于表头列数；`figure` 必填 `path`，可选 `caption`、`width`（cm）；`code` 放真实源码节选。
- `figure.path` 只能取自 `compact.allowed_asset_paths`（或 `figures[].path`），禁止编造文件名；优先使用 `figures` 中与本节直接对应的图；没有合适图片时不放 `figure`。
- `provenance` 三字段写全：`mode`（`user_data`/`local_material`/`analysis`/`needs_input`）、`source_block_ids`（从 `〔来源 blk_000xx ...〕` 抄编号，不写进正文）、`notes`。
- `unresolved_questions` 没有写 `[]`；缺真实数据时写清具体缺哪项。它只用于溯源与最终对话汇报，不渲染进 DOCX，不要在 `blocks` 里重复写占位。
- 一次批量写完 3～5 个小节（并行写文件即可）后运行一次 `check-sections --json`，按 `invalid` 的路径错误修正对应文件。**不要每写一个就检查一次，也不要回读已 valid 的小节。**
- `contexts/<id>.compact.json` 的 `budget` 给出参考 `target_chars`/`max_chars`（由 `outline.layout.target_body_pages` 估算，约 850 字/页）；`check-sections` 返回的 `over_budget` 会列出超限小节。**在首次 `finalize` 之前**优先把 `over_budget` 小节压回 `max_chars` 附近，避免页数超限后整篇返工；预算只用于提示与定位，不会在 compose 中静默截断正文。

### 局部返工预算

- 每个小节最多 **2 次修正轮次**（首次写 + 最多 2 次针对校验错误的修改）。
- 只改错误点名的字段或小节；禁止为一个小节格式错误重写其他已 `valid` 的小节。
- 超过 2 次仍不合法就停止并向用户报告原始校验错误。

## 5. 一次 finalize（本地，0 LLM token）

```bash
python -m labreport finalize --workdir "WORK_DIR" --docx "OUT_DOCX" --json
```

- 这一条命令完成 `compose` → `validate` → `build` → `check-report`；页数上下限、封面页数、编号风格、样式默认读 `outline.json` 的 `layout`/`style`，LibreOffice Kit 自动发现（无需手动传 `--node`/`--kit-cli`，也**绝不使用 Word COM**）。
- 返回 JSON：`ok`、`report_json`、`docx`、`check_report`（含 `pages`/`body_pages`/`issues`/`warnings`）、`unresolved_total`、`unresolved_questions`。
- `ok=true` 且 `issues=[]`：**立即结束验收**，不要再渲染 PDF、不要读页面图、不要再统计页数。
- 有 `issues`：只修被点名的 section 或 `outline.json` 的 `style`/`layout`，再跑一次 `finalize`。**最多 2 次**；不要为 `warnings` 重写正文或反复渲染。
- 页数超限：只精简超预算的章节内容，或确认 `layout.h1_page_break=false`、`layout.max_body_pages` 正确；不要整篇重写，不要在 compose 中静默截断。
- 需要 PDF 且本机有 LibreOffice 时加 `--pdf`；没有就不生成，不要改用 Word。
- 若用户后续只改某一节或某张图：改 `sections/<id>.json` 后重新 `finalize` 即可（0 token）。

## 6. 最终回复（简短）

只向用户报告：

- 生成的 `docx`（和 PDF 如生成）、`report.json`、`*_provenance.json` 路径；
- `finalize` 返回的页数/正文页数、`check-report` 是否通过（`ok`、issues/warnings 摘要）；
- `unresolved_total` 数量，并在对话中逐条列出**正文未写占位、但实际缺失的真实数据或材料**（来自 `unresolved_questions`；不要泄露完整学号等敏感串），提醒用户是否补真实数据；
- 本次哪些阶段由本地脚本完成（0 LLM token），正文由宿主 Agent 撰写（消耗宿主 Agent 上下文 token；本地 `usage.jsonl` 只统计直调 API 模式，统计不到宿主订阅额度内部 token）。
