---
name: labreport
description: 从 PDF、DOCX、PPTX、图片和代码等材料生成省 token、不暗中伪造数据的中文实验报告。本地 Python 负责解析、OCR、提取图片图注与上下文、检索上下文包、Schema 校验和 DOCX 排版；Agent 逐小节读取精简上下文并写 sections/<id>.json，必要时查看小节关联的公开图片。适用于课程实验、课程设计与实训报告。
---

# LabReport 材料到报告（薄 Skill 前端）

## 核心分工与硬规则

- **本地脚本（0 LLM token）**：读取文件、提取正文/表格、扫描页 OCR、按文档顺序提取图片及其图注/前后文、筛选相关原文与相关图片、生成上下文包、校验小节、合成 `report.json`、排版 DOCX。
- **你（宿主 Agent）只做两件事**：必要时精简确认 `outline.json`；逐个读取 `contexts/<section_id>.json`，参考其中的 `figures`（必要时用图像查看工具打开本地图片文件），写出对应的 `sections/<section_id>.json`。
- **绝不**通读原始材料大目录、完整 `blocks.json`、`extracted/` 缓存目录，或一次读入全部 `contexts/*.json`。不要修改 `labreport/` 渲染源码。
- **不在正文留缺失占位，也不在正文编造“本人实测”**：缺本人实测数据、截图或参数时，`blocks` 中**不要写** `【待补充…】`、`【待填写】` 或“请用户补充”字样，正文与表格单元格都不写。改用基于材料、指导书示例或一般原理的描述性表述（预期现象、判定标准、操作要点、原因分析，或注明“按实验要求/参考示例/预期结果”的说明）把内容写完整、写充实。缺少的真实数据写进 `unresolved_questions`（不会进正文），由你在对话框里汇总告诉用户。只有用户明确要“演示草稿”时才可写模拟值，且必须显著标注“演示数据/非实测”。
- **心得由你代写**：实验心得/总结体会部分直接以完成实验的学生第一人称口吻写自然、具体的心得（对原理与流程的理解、容易出错的环节与原因、解决思路与收获），结合本实验具体内容展开；不写让用户填心得的占位，不编造过于具体的虚构事故或他人评价。
- **绝不默认运行用户项目或安装依赖截图**：本 Skill 不会像重型 Agent 那样为了截图反复搭环境、装包。用户明确要求代跑代码时，把它作为单独授权任务处理；产出的真实截图保存到材料目录后重新运行本地准备命令，只更新受影响的单元。
- **排版问题不触发正文重生**：字体、字号、行距、封面、表格宽度或分页问题只改本地样式参数或对应 JSON 字段，然后重新 `compose`，不得为此重新让模型写正文。

## 0. 环境检查

确认命令可用：

```bash
python -m labreport --version
```

若提示没有 `labreport` 模块，先向用户确认本地仓库位置，经同意后再安装（不要自行克隆陌生仓库）：

```bash
cd "REPO_PATH"
python -m pip install -e .
# 需要解析 PDF 时安装 PDF extra（也可合并为 .[pdf,pptx]）：
python -m pip install -e ".[pdf]"
```

扫描 PDF 需要本地 OCR。默认后端是 RapidOCR（安装 `.[ocr]` extra 即可，纯本地运行、自带中英文模型），识别失败时回退到本机 Tesseract（若有）。若两者都不可用，扫描任务页会被本地门禁拦住；需告知用户运行 `pip install -e ".[ocr]"`、提供文字版 PDF/DOCX，或由用户明确同意忽略（见下文）。

下文命令中的 `"MATERIAL_DIR"`、`"WORK_DIR"`、`"OUT_JSON"` 都是占位符，执行前替换成用户实际的绝对路径（或正确的相对路径）。

## 1. 零模型 token 完成本地准备

运行一条命令完成**材料抽取 + 本地大纲 + 分节上下文包**：

```bash
python -m labreport draft "MATERIAL_DIR" --workdir "WORK_DIR" --local-outline --plan-only
```

如果用户明确不需要 OCR，追加 `--no-ocr`。

这条命令不会调用任何模型。它会生成：

- `brief.json`：压缩后的角色清单、格式线索、要求摘录与 `figure_overview`（材料中公开图片的图注/上下文清单，供你看）；
- `outline.json`：本地标题大纲（不存在时创建，默认不覆盖已有大纲）；
- `contexts/<section_id>.json`：每个小节独立的检索材料包，其中 `figures` 是该节相关的公开图片（`path`、`caption`、`context`）；
- `assets.json`：全部图片资产及图注/上下文/来源角色（`public: false` 的 personal/sample 图片不会进入 `figures`，不要查看或引用）；
- `student.json`：封面与学籍信息，**只在本地合并**；
- `facts.md`：可选的用户真实实验事实补充（`#` 开头注释行不送模型）；
- `asset_notes.md`：可选图片内容说明（`路径 = 说明`，去掉 `#` 才生效；文档内嵌图已有图注时通常无需填写）。

如果工作目录已存在，说明可能是续跑：**不要加 `--force-outline`**，先检查现有 `outline.json` 和已完成的小节。

## 2. 先处理未解析来源与封面信息

运行本地进度检查：

```bash
python -m labreport check-sections --workdir "WORK_DIR" --json
```

注意：还有缺失或未通过项时，该命令返回退出码 `1` 是正常的，**stdout 仍是 JSON 进度报告**。

- 若 `source_issues` 非空：说明任务/评分 PDF 有扫描页没识别出文字，或者某 PDF 完全没抽出文字。**必须暂停写作并告诉用户具体文件页码**，请用户安装 RapidOCR（`pip install -e ".[ocr]"`）、提供文字版 PDF/DOCX，或明确确认“允许忽略这些页”。不要把未识别当成“老师没有这项要求”。只有用户明确同意后，`compose` 才可加 `--allow-incomplete-sources`。
- 若 `warnings` 非空（例如旧版 `.doc`/`.ppt` 转换失败、文件解析异常）：这是**非阻断警告**，流程可以继续，但你必须在对话中明确告诉用户：哪些文件没读出来、警告原因、建议手动另存为 `.docx/.pptx`（或文字型 `.pdf`）或安装 Office，以及“文档损坏/加密/扫描件时可能只能提取空内容，继续生成可能得到空白或缺少依据的报告”。同时查看 `brief.json` 的 `source_warnings`；写作时不能假装读过这些失败文件。
- `student.json`：默认不生成封面，因此学籍字段通常不会出现在文档里；如果用户想保留姓名学号或提供封面模板，在 `cover` 写封面路径后 `compose` 会生成封面并在本地填入非空学籍信息。若用户给了学校封面模板，在 `cover` 写其路径（相对 `WORK_DIR` 或绝对路径），`cover_paragraphs` 按需在 `outline.json` 设置。**学籍信息不要写进小节 JSON，也不要在对话里复述。**

## 3. 按需精简大纲（可跳过）

只读 `brief.json` 和 `outline.json`，不读原始材料全文。若老师要求与本地标题大纲一致，**直接跳到第 4 步，零修改最省 token**。

需要调整时，编辑 `WORK_DIR/outline.json`：

- `meta.report_title` 非空；`meta` 里不要填个人学籍（放 `student.json`）。
- `requirements` 是 `[{"id":"r1","text":"...","source_ids":[]}]`（可空数组）。
- `sections` 是非空数组，每项形如：
  ```json
  {
    "id": "s001",
    "headings": [{"level": 1, "text": "1 实验概述"}, {"level": 2, "text": "1.1 实验目的"}],
    "goal": "本节要说明什么，依据什么证据",
    "context_queries": ["实验目的", "温度阈值"],
    "requirement_ids": ["r1"]
  }
  ```
  `id` 用唯一的 ASCII 字母数字/`_`/`-`（不要用斜杠）；`headings` 是一级到本节标题的完整路径、层级不倒退；相邻单元共享的一级标题在合成时会自动只输出一次；`requirement_ids` 必须引用 `requirements` 中存在的 id。
- 修改 `outline.json` 后运行一次，重建本地上下文包（仍 0 token）：
  ```bash
  python -m labreport context --workdir "WORK_DIR"
  ```

## 4. 逐小节读取上下文并写文件

再次运行第 2 步的 `check-sections --json`，得到当前 `missing`（缺失）与 `invalid`（无效）列表。只处理列表中的 ID，已经 `valid` 的小节不要重写。

对每个待写单元，严格一次处理一个：

1. **只读取** `WORK_DIR/contexts/<id>.json`（用文件读取工具，不要把内容复述到聊天里）。
   - 先读 `figures`：这些是材料中与本节相关的公开图片及图注/上下文。指导书里的拓扑图、接线图、步骤示意和命令截图往往承载正文没有写全的关键信息。
   - 如果 `figures` 非空，且本节涉及实验步骤、拓扑、接线、配置命令或结果分析，**用图像查看工具打开其中最相关的 1～4 张本地图片**（`WORK_DIR/<figure.path>`）确认图中内容，再动笔；图片内容与图注/上下文冲突时以图片为准并在 `provenance.notes` 说明。只查看 `figures` 中列出的公开图片，不要主动查看 `public: false` 或 `allowed_assets` 里的其他图片。
   - 图片里的命令、端口号、IP、拓扑连接和示例输出可以作为报告内容引用，但要注明是“实验指导书/任务材料中的示例或要求”；**图片中他人的运行结果不能写成你自己的实测结果**，自己的实测数据缺失时按描述性预期/示例表述展开并记入 `unresolved_questions`。
2. 用文件写入工具创建 `WORK_DIR/sections/<id>.json`，不要在你的普通回复里输出这份 JSON。格式固定为：

```json
{
  "blocks": [
    {"type": "p", "text": "正文段落，支持 **加粗** 和 `行内代码`。"},
    {
      "type": "table",
      "caption": "表 1-1 测试数据",
      "headers": ["项目", "数值"],
      "rows": [["温度", "25 ℃"]],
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

- `blocks` 只能是 `p`、`plain`、`ref`、`bullets`、`table`、`figure`、`code`；**不能出现 `h1/h2/h3` 或 `pagebreak`**（标题由大纲自动生成）。
- `p` / `plain` / `ref` / `code`：必填 `text`（字符串）。
- `bullets`：必填 `items`（字符串数组）。
- `table`：必填 `headers`、`rows`；可选 `caption`、`widths`；每行列数等于表头列数；单元格支持字符串或数字。
- `figure`：必填 `path`，可选 `caption`、`width`（正数，厘米）。**只能照抄 `context.allowed_assets` 中的 `path`**，禁止编造文件名。优先使用 `context.figures` 中与本节直接对应的图（如拓扑图、接线图、步骤示意），`caption` 用其图注或准确描述；`context.asset_notes` 明确说明的图片也可使用。不要插入与本节无关的图；没有合适图片时不放 `figure`。
- `code`：放真实源码节选，不贴无关长代码。
- `provenance` 三个字段写全：`mode`（`user_data`/`local_material`/`analysis`/`needs_input`）、`source_block_ids`（从上下文 `〔来源 blk_000xx ...〕` 里抄编号，不要放进正文文字）、`notes`。
- `unresolved_questions` 没有则写 `[]`；缺真实数据时写清具体缺哪一项（例如“缺少本人实测的 VLAN 连通性 ping 记录”）。它只用于本地溯源与最终对话汇报，**不会渲染进 DOCX**，所以不要在 `blocks` 里重复写占位。

3. 一次写完一批（如 3～5 个）后运行 `check-sections --workdir "WORK_DIR" --json`，按返回的 `invalid` 路径错误修正对应文件。

### 局部返工预算

- 每个小节最多 **2 次修正轮次**（首次写 + 最多 2 次针对校验错误的修改）。
- 只改错误点名的字段或小节；禁止为了一个小节格式错误重写其他已 `valid` 的小节。
- 超过 2 次仍不合法就停止，向用户报告该小节的原始校验错误，不做无限循环。

## 5. 本地合成、预检与生成报告（全部 0 LLM token）

```bash
python -m labreport compose --workdir "WORK_DIR" -o "OUT_JSON"
python -m labreport validate "OUT_JSON"
python -m labreport build "OUT_JSON"
# 已安装 LibreOffice 且用户需要 PDF 时：
python -m labreport build "OUT_JSON" --pdf
```

- 若 `compose` 或 `validate` 报**字段/表格列数/图片路径**错误：只改报错小节 JSON 中对应块，再重新执行 `compose`；不重写其他小节。
- 若报**表格总宽/图片宽度超版心**：优先调整该表 `widths` 或该图 `width`（本地单位 cm），再 `compose` + `validate`；仍不要重生成文字。
- **封面默认不生成**：不传 `cover` 时，`compose` + `build` 直接输出正文第一页（A4、页码从 1 开始、无封面分页）。只有用户明确要封面时，才用 `compose --cover 封面.docx`（或在 `student.json`/`outline.json` 的 `cover` 写路径）后重新 `compose`。
- 若只是字体、字号、行距、封面问题：用 `compose --style body_size=12`（可重复多个 `--style`）或修改 `student.json` / `--cover` 后重新 `compose`，再 `build`；**绝不运行正文生成**。
- 如果用户后续只改某一个实验结论或某张图：直接改 `sections/<id>.json` 对应块，再重新 `compose` + `build`（0 token），不必让 Agent 重新创作整节。

## 6. 最终回复（简短）

只向用户报告：

- 生成的 `report.json`、`.docx`（和 PDF 如生成）路径；
- `report_provenance.json` 路径、`unresolved_total` 数量，并在对话框里逐条列出**正文未写占位、但实际缺失的真实数据或材料**（从各节 `unresolved_questions` 汇总，提醒用户是否补真实数据；不要泄露完整学号等敏感串）；
- 本次哪些阶段由本地脚本完成（0 LLM token），正文由宿主 Agent 撰写（消耗宿主 Agent 上下文 token；本地 `usage.jsonl` 只统计直调 API 模式，统计不到宿主订阅额度内部 token）。
