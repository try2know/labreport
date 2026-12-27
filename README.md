# LabReport

> 从 PDF/DOCX 等材料或 TOML/JSON 内容规范，生成排版规范、结构可校验的中文实验 / 课程设计报告。

![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![Version](https://img.shields.io/badge/version-0.3.0-blue)
![License](https://img.shields.io/badge/License-MIT-green)
![Output](https://img.shields.io/badge/Output-DOCX%20%2F%20PDF-2b579a)

LabReport 0.3.0 的核心是**本地工具优先**：把材料解析、OCR、检索、Schema 校验、上下文压缩、排版编译、页数/格式检查、报告收尾都做成可重复调用的本地工具；模型只负责可选的大纲规划和逐节正文写作。目标是让报告可验证、可复现、可审计，而不是让模型直接拼 Word。

- **本地工具链**：`capabilities`、`ingest`、`schema`、`validate`、`compose`、`finalize`、`check-report` 等都在本机运行；本地步骤不调用 LLM、不消耗模型 token。
- **可选 AI 写作**：`draft` 既可直调 OpenAI 兼容 API / 本地 Ollama，也可由宿主 Agent 按 `skills/labreport` 逐节写 JSON；AI 只进入“大纲/正文”环节，不进入结构和版式验收。
- **输出可验收**：`finalize` 用本地编排把合成、构建、页数/样式检查一次跑完；`check-report` 只依赖 LibreOffice Kit / soffice，不依赖 Microsoft Word COM；检查结果以结构化 `issues`/`warnings` 返回，便于定位和重试。
- **材料入口与断点续跑（0.2.0 引入）**：读取 PDF、DOCX、PPTX、文本、代码和图片，本地解析、OCR 兜底、按哈希缓存并生成逐节检索上下文；旧版 `.doc`/`.ppt` 可按本机可用的 Office/WPS/LibreOffice 后端转换，失败时给出警告并继续。
- **下游确定性引擎**：按 Schema 校验后的内容块本地组装 Word，可配置宋体/黑体/行距、封面模板、表格、插图、代码块和页码；下游渲染与验收全程 **0 LLM token**。

本项目是从一次 30 余页课程设计报告的实际生成流程中抽出来的，仓库内附带通用封面模板、功能示例、图表生成脚本、单元测试和 GitHub Actions。学校校徽和原课程报告内容不随仓库分发。

## 0.3.0：本地工具成为验收中心

- `capabilities --json` 一次给出环境、命令、默认样式、`style_presets`、`outline.layout`、`check-report` 命令与自动发现的 LibreOffice Kit/soffice 路径，减少运行中的环境探测。
- `finalize` 一条命令完成 `compose → validate → build → check-report`，页数/样式/编号默认读取 `outline.json` 的 `layout`/`style`，检查通过即结束，不再把逐页渲染看图作为常规验收。
- `contexts/<id>.compact.json` 提供精简上下文；同一 H1 下的多个 H2 合并为写作单元（`subheadings`）；本地大纲可输出 `budget` 并在 `check-sections` 中提示超限小节。
- `check-report` 自动发现 LibreOffice Kit，清理临时目录时不再因 Windows safe-delete 钩子让命令异常退出；检查项包括总页数/正文页数、页码域、标题、题注/引用、编号、占位符、样式、图表数量和元数据。
- 本地工具不替代内容判断：`check-report` 检查结构/格式/页码/题注引用，不判断事实和语义；语义、数值与题注口径仍由用户或上层 Agent 复核。

## 本地工具链

| 工具 | 作用 | 是否调用 LLM |
|---|---|---|
| `capabilities --json` | 环境/命令/样式预设/Kit 路径发现 | 否 |
| `ingest` / `draft --plan-only` | PDF/DOCX/PPTX/OCR/文本/代码解析，生成材料摘要、上下文和检索片段 | 否 |
| `schema` / `validate` | 结构 Schema 导出、内存预检、精确字段路径报错 | 否 |
| `compose` / `finalize` | 合并论文内容、构建 DOCX、页数/样式检查；PDF 可选（`--pdf`） | 否 |
| `check-report` | 核对页数、页码、标题、题注/引用、占位符、样式、图表、元数据 | 否 |
| `usage.jsonl` / 响应缓存 | 计量模型用量、复用历史响应、断点续跑 | 否（仅记录/缓存） |

**这些本地工具是报告的“验收器”和“编译器”**：模型可以建议怎么写，但不能替代 Schema 校验、排版、分页和结构检查；项目也不要求模型在生成后反复“看图猜版式”。

版本说明见 [CHANGELOG.md](CHANGELOG.md)。

<p align="center">
  <img src="docs/preview-cover.png" alt="示例封面" width="42%">
  <img src="docs/preview-body.png" alt="示例正文页" width="42%">
</p>

## 特性

- **封面模板化**：加载任意 `cover.docx` 作为封面；带 `{{report_title}}`、`{{student_name}}` 等占位符时自动填充，没有占位符时原样保留，适合直接套用学校封面。
- **模板截断**：如果学校模板后面还带着「任务要求」等页面，可用 `cover_paragraphs` / `--cover-paragraphs N` 只保留前 N 段作为封面。
- **中文排版规范**：默认一级标题黑体三号居中、二级标题黑体四号、正文宋体五号 1.5 倍行距、首行缩进 21pt、英文 Times New Roman；全部可在 `[style]` 中覆盖。
- **内容即数据**：支持 h1/h2/h3、正文、无缩进段落、参考文献、项目符号、表格、插图、代码块、分页；支持 `**加粗**` 和 `` `行内代码` ``。
- **自动排版细节**：表格自动加边框、表头底纹、表头跨页重复，行不允许跨页拆开；图片自动居中并校验宽度；图注 / 表注 9pt 居中；代码块带浅灰底纹。
- **页码**：默认不生成封面、正文从第 1 页开始并显示页码；指定封面时，自带通用封面用 `titlePg` 隐藏封面页脚，自定义封面保留自己的页眉页脚设置。
- **配套绘图工具**：`labreport.diagrams.Canvas` 用 Pillow 画方框、菱形、箭头和标签，适合批量生成架构图 / 流程图。
- **材料入口与断点续跑**：本地抽取 PDF/DOCX/PPTX/文本/代码，扫描页默认使用本地 RapidOCR（`ocr` extra）并可回退 Tesseract；分节上下文缓存、坏节单独重试、上下文未变的已完成小节自动跳过，材料/大纲变化后未手动改过的小节自动重生成并保护手动修改，改排版不触发正文重生。
- **双 AI 入口共用内核**：既可 `labreport draft` 直调 OpenAI 兼容 API / Ollama（内置 token 用量日志与响应缓存），也可用 `skills/labreport` 让宿主 Agent 逐节写 JSON。
- **真实数据优先**：默认不生成暗中模拟的数据；正文不写 `【待补充…】` 占位，缺实测值改用预期/规范/示例的描述性表述把报告写完整，并将缺失项写入 `unresolved_questions` 与 `*_provenance.json`（合成后在命令行列出，供用户自行决定是否补真实数据）。关键扫描任务页未识别时，写正文与合成报告默认双重拦截。
- **Schema 约束与预检**：导出标准 JSON Schema（Draft 2020-12）供外部工具或模型结构化输出参考；本地纯 Python 校验给出精确到字段路径的错误；`validate` 可在内存中完整预检而不写报告文件，全程 0 LLM token。
- **两种底层用法**：命令行 `labreport`（`draft`/`ingest`/`outline`/`plan`/`context`/`write`/`check-sections`/`compose`/`finalize`/`build`/`validate`/`check-report`/`capabilities`/`schema`/`init`），或 Python API；报告规范支持 TOML、JSON（YAML 可选）。
- **交付后本地检查**：`check-report` 在 DOCX 生成后检查总页数/正文页数、页码域、题注/引用、占位符、图片/表格数量和样式；页数用 LibreOffice 统计（自动发现 LibreOffice Kit 或 `soffice`），不使用 Microsoft Word COM。`--json` 返回结构化 `issues`/`warnings`，适合让 Agent 只修复点名的块。
- **低步骤工作流**：`capabilities --json` 一次给出环境/样式预设/命令；`contexts/<id>.compact.json` 给宿主 Agent 的精简上下文；多章文档中同一 H1 下的多个 H2 自动合并为一个写作单元（`subheadings`，在 blocks 中用 h2/h3 写出）；`finalize` 一次完成 compose+validate+build+check-report，页数/样式/编号默认读 `outline.json` 的 `layout`/`style`，`check-report` 通过即结束，不再逐页渲染看图。
- **可选 PDF**：`--pdf` 调用本机 LibreOffice 导出；没有 LibreOffice 也可以用 Word 另存为 PDF。
- **工程化**：自带示例报告、单元测试、CI、通用封面模板和图表脚本。

## 快速开始

要求 Python 3.11+（标准库自带 `tomllib`）。

```powershell
git clone https://github.com/try2know/labreport.git
cd labreport

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
source .venv/bin/activate

python -m pip install -U pip
pip install -e .
```

> 如果已经下载到本地，直接 `cd` 到仓库根目录执行安装即可；需要解析 PDF/PPTX/扫描页时，把安装命令换成 `pip install -e ".[pdf,pptx,ocr]"`。

生成仓库自带的示例：

```powershell
python examples/demo/make_figures.py
python -m labreport build examples/demo/report.toml
# 需要先安装 LibreOffice：
python -m labreport build examples/demo/report.toml --pdf
```

> 安装后命令是 `labreport`；未安装时用 `python -m labreport`，两者等价。

### 起点是一堆 PDF / DOCX 材料，而不是 `report.toml`

先按材料类型安装解析依赖（核心包本身不捆绑 PDF/PPT 解析库；直调模型走纯标准库 HTTP，无需 OpenAI SDK）：

```powershell
pip install -e ".[pdf,pptx]"
```

**方式 A：命令行直调 OpenAI 兼容 API 或本地 Ollama**

```powershell
$env:LABREPORT_API_KEY = "你的密钥"          # 本地 Ollama 不需要云端 Key
$env:LABREPORT_BASE_URL = "https://你的服务商兼容地址/v1"
$env:LABREPORT_MODEL = "你的模型名"

# 一键：材料 → 大纲 → 逐节正文 → report.json（断点可续跑）
python -m labreport draft "材料目录" --workdir "work_cache" -o "out/report.json"
python -m labreport validate "out/report.json"
python -m labreport build "out/report.json" --pdf

# 本地 Ollama（原生 JSON Schema 约束）示例：
# python -m labreport draft "材料目录" --workdir "work_cache" --provider ollama --model "本地模型名"
```

**方式 B：零规划模型准备 + 宿主 Agent 薄 Skill**

先只用本地脚本把材料、上下文和验收能力准备好（0 LLM token），再让 Codex / Claude Code 等支持 Skill 的 Agent 使用仓库里的 [`skills/labreport/SKILL.md`](skills/labreport/SKILL.md) 逐节写 JSON：

```powershell
python -m labreport capabilities --json
python -m labreport draft "材料目录" --workdir "work_cache" --local-outline --plan-only
# 宿主 Agent 按 skills/labreport/SKILL.md 逐节写 work_cache/sections/<id>.json 后：
python -m labreport finalize --workdir "work_cache" --docx "out/report.docx" --json
```

`finalize` 会在本地完成 compose、构建和 `check-report`；需要单独控制构建步骤时，仍可使用 `compose → validate → build` 或直接 `check-report`。

默认不生成封面；如需封面和学籍信息，在 `work_cache/student.json` 本地填 `cover` 路径与姓名学号（学籍只在本地合并，不送给模型），并在 `facts.md` 补充真实实验数据；文档内嵌图片的图注与上下文会自动进入 `contexts/<id>.json` 的 `figures`，只有没有上下文的独立图片才需要在 `asset_notes.md` 补充说明。扫描 PDF 的本地 OCR 默认用 RapidOCR（`pip install -e ".[ocr]"`，纯本地运行、自带中英文模型），Tesseract 作为回退。

若材料含旧版 `.doc`/`.ppt`，可先用 `python -m labreport doctor` 检查本机 Office 转换后端（该命令也会列出 RapidOCR/Tesseract 可用性）；没有可用 Office 时转换不会中断流程，但会明确警告“可能生成空白或缺少依据的报告”，并提示你手动另存为 `.docx/.pptx` 或文字型 `.pdf`。PowerPoint COM 转换时会短暂显示窗口（PowerPoint 自动化限制）。

完整命令、双入口工作流、token 缓存语义与隐私边界见 **[docs/draft.md](docs/draft.md)**。若你已经有写好的 TOML/JSON，直接使用下文 `labreport init` 和 `labreport build` 即可。

新建自己的报告项目：

```powershell
labreport init myreport
cd myreport
# 编辑 report.toml、替换 cover.docx 后：
labreport build report.toml --pdf
```

`init` 会在目标目录生成：

```text
myreport/
├── cover.docx     # 通用封面模板（可替换成学校封面）
└── report.toml    # 内容规范示例
```

## 使用自己的学校封面

1. 将封面单独保存为 `cover.docx`（只用封面那几页，不要包含后面的要求页）。
2. 在 `report.toml` 里指定：

   ```toml
   cover = "cover.docx"
   ```

3. 可选：在 `[meta]` 中填写姓名、学号、课程等信息。如果封面里有占位符，它们会被替换：

   ```toml
   [meta]
   report_title = "基于 OpenHarmony 的智能环境感知小车设计与实现"
   course_name = "嵌入式系统设计"
   student_name = "张三"
   student_id = "2026000000"
   submit_date = "2026 年 12 月"
   school_name = "示例大学"
   ```

   内置封面的占位符包括：`course_name`、`course_code`、`report_title`、`student_name`、`student_id`、`class_name`、`teacher_name`、`submit_date`、`school_name`。占位符必须保持在同一段 run 里；没被填的占位符会在命令行给出提示。

4. 如果模板后面多了页面，保留前 N 段：

   ```toml
   cover_paragraphs = 44
   ```

   或临时指定：

   ```powershell
   labreport build report.toml --cover "我的封面.docx" --cover-paragraphs 44
   ```

   数字是模板里「封面部分」的段落数，可在 Word 里数，或先不加参数生成一次看看是否多带了页面。

5. 封面页眉 / 页脚完全沿用模板。自带模板已处理为：封面不显示页码、正文从第 1 页开始；学校模板如果有页码域，原样保留。

> 不要把学校校徽、学校模板或包含个人信息的完整报告直接提交到公开仓库，除非你有权这样做。

## 内容文件怎么写

最常用的写法是 TOML：

```toml
cover = "cover.docx"
output = "report.docx"

[meta]
report_title = "实验报告"
student_name = "张三"

[[sections]]
type = "h1"
text = "1  概述"

[[sections]]
type = "p"
text = "正文支持 **加粗** 和 `行内代码`，自动首行缩进。"

[[sections]]
type = "h2"
text = "1.1  数据"

[[sections]]
type = "table"
caption = "表 1-1  示例"
headers = ["项目", "说明"]
widths = [4.0, 10.0]
rows = [["A", "示例"], ["B", "示例"]]
```

所有块类型：

| 类型 | 必填字段 | 可选字段 | 说明 |
|---|---|---|---|
| `h1` `h2` `h3` | `text` | `h1.page_break` | 一级标题默认另起一页 |
| `p` | `text` | — | 首行缩进正文，可含行内标记 |
| `plain` | `text` | — | 不缩进正文 |
| `ref` | `text` | — | 悬挂缩进参考文献条目 |
| `bullets` | `items` | — | 项目符号列表 |
| `table` | `headers`、`rows` | `caption`、`widths` | 宽度单位为 cm |
| `figure` | `path` | `caption`、`width` | `path` 相对内容文件；默认宽 14 cm |
| `code` | `text` | — | 每行一个段落，带底纹 |
| `pagebreak` | — | — | 分页 |

完整字段、版式参数和校验规则见 [docs/spec.md](docs/spec.md)。

### Schema 约束与免落盘预检

如果把内容交给 AI 生成，建议让模型输出 JSON 内容块，并在本地先做 Schema 校验和预检，而不是让模型直接改排版脚本：

```powershell
# 导出标准 JSON Schema（也可直接读取 docs/report.schema.json）
python -m labreport schema -o report.schema.json

# 在内存中完成 Schema、模板版心、图片路径与宽度检查；不写出 DOCX/PDF，0 LLM token
python -m labreport validate examples/smartcar/report.toml
```

校验失败时会输出类似 `$.sections[0].rows[1]` 的精确字段路径，异常摘要默认最多展示 8 条问题。JSON Schema 约束的是结构而不是事实真假，且各模型服务商对严格结构化输出的关键字子集支持不同，接入模型 API 前请按需裁剪。完整说明、Python API 和模型接入注意事项见 [docs/schema.md](docs/schema.md)。

## 图表生成

`labreport.diagrams` 提供很薄的 Pillow 封装：

```python
from labreport.diagrams import Canvas, PALETTE

c = Canvas(1200, 600)
c.box(40, 40, 320, 100, "上位机", fill=PALETTE["qt"])
c.arrow([(360, 90), (520, 90)], label="UDP")
c.box(520, 40, 320, 100, "Hi3861", fill=PALETTE["hi"])
c.save("figures/architecture.png")
```

完整示例见 [examples/demo/make_figures.py](examples/demo/make_figures.py)，API 说明见 [docs/diagrams.md](docs/diagrams.md)。Linux 下请先安装中文字体（例如 `fonts-noto-cjk`）；也可以用环境变量 `LABREPORT_FONT` 指定字体文件。

## Python API

```python
from labreport import Report

r = Report(
    "cover.docx",
    meta={"report_title": "实验报告", "student_name": "张三", "school_name": "示例大学"},
)
r.h1("1  概述")
r.p("正文支持 **加粗** 和 `行内代码`。")
r.table("表 1-1  示例", ["A", "B"], [["1", "2"], ["3", "4"]], [5, 9])
r.figure("figures/architecture.png", "图 1-1  架构", width=14)
r.code("int main(void)\n{\n    return 0;\n}")
r.save("report.docx")
```

也可以直接读取规范文件：

```python
from labreport import build_from_spec

result = build_from_spec("report.toml", pdf=False)
print(result.docx, result.missing_placeholders)
```

更多参数见 [docs/api.md](docs/api.md)。

## 示例

- [examples/demo/report.toml](examples/demo/report.toml)：功能示例（封面、标题、段落、表格、架构图、流程图、代码、参考文献、附录）。
- [examples/demo/make_figures.py](examples/demo/make_figures.py)：用 `Canvas` 重新生成示例图。
- [examples/smartcar/report.toml](examples/smartcar/report.toml)：完整课题案例（智能小车课程设计，**已脱敏**），包含 174 个内容块、6 张代码绘制示意图和 4 张示例素材图。配套说明与隐私处理清单见 [examples/smartcar/README.md](examples/smartcar/README.md)，示意图可用 [make_figures.py](examples/smartcar/make_figures.py) 重新生成。
- [templates/cover.docx](templates/cover.docx)：通用封面模板。
- `scripts/make_template.py`：维护者重新生成通用封面模板用。

## 项目结构

```text
labreport/
├── labreport/              # Python 包
│   ├── builder.py          # Report：正文构建与排版
│   ├── cover.py            # 通用封面、占位符填充
│   ├── styles.py           # 字体 / 字号 / 行距等样式配置
│   ├── spec.py             # TOML/JSON/YAML 读取、预检与构建入口
│   ├── json_schema.py      # JSON Schema 导出与纯 Python 校验
│   ├── capabilities.py     # 环境/命令/样式预设/LibreOffice Kit 本地发现
│   ├── check_report.py     # 本地页数、页码、题注/引用、占位符与样式检查
│   ├── ingest.py           # 本地 PDF/DOCX/PPTX/文本/图片抽取、图注上下文、OCR 与缓存
│   ├── office_convert.py   # 旧版 .doc/.ppt 转换：本机 Office COM / WPS(实验性) / LibreOffice 与后端检测
│   ├── retrieval.py        # 中文友好 BM25 检索与提示脱敏
│   ├── llm.py              # OpenAI/Ollama 客户端、响应缓存与 token 日志
│   ├── draft.py            # 双入口共享的大纲、上下文、分节写作与合成内核
│   ├── draft_cli.py        # ingest/outline/plan/write/compose/draft 等命令
│   ├── diagrams.py         # Pillow 绘图辅助
│   ├── pdf.py              # LibreOffice PDF 导出
│   ├── cli.py              # 命令行入口
│   └── utils.py            # python-docx 低层辅助
├── skills/labreport/       # 随仓库分发的薄 Agent Skill（入口 B）
├── templates/cover.docx    # 通用封面
├── examples/demo/          # 功能示例与图表脚本
├── examples/smartcar/      # 完整脱敏课题案例（内容、图片与绘图脚本）
├── scripts/                # 维护者脚本（重新生成封面模板）
├── tests/                  # unittest 测试
├── docs/                   # 详细文档与示例预览图
├── CHANGELOG.md            # 版本变更记录
├── pyproject.toml
└── README.md
```

## 默认排版规范

| 项目 | 默认值 |
|---|---|
| 一级标题 | 黑体三号（16pt），居中，1.5 倍行距，段前/段后 12pt |
| 二级标题 | 黑体四号（14pt），左对齐，1.5 倍行距 |
| 三级标题 | 黑体小四（12pt），左对齐 |
| 正文 | 宋体五号（10.5pt），1.5 倍行距，首行缩进 21pt，两端对齐，英文 Times New Roman |
| 图注 / 表注 | 宋体 9pt，居中 |
| 表格文字 | 宋体 9pt，单倍行距 |
| 代码 | Consolas 8.5pt，浅灰底纹 |
| 页边距 | 以封面模板为准；通用封面为左右 3.2cm、上下 1.8cm |

这些值可以在 `report.toml` 的 `[style]` 里覆盖；完整字段见 [docs/spec.md](docs/spec.md)。

## PDF 导出

方式一（可选）：安装 LibreOffice，然后：

```powershell
labreport build report.toml --pdf
```

`labreport.pdf.export_pdf()` 会自动找 `soffice`；也可以设置环境变量 `SOFFICE` 指向可执行文件。找不到 LibreOffice 时会给出明确错误。

方式二：在 Word 中打开生成的 `.docx`，另存为 PDF。生成的文件不依赖宏，也没有外部数据链接。

Linux / macOS 上如果 PDF 中文字体不对，请先安装中文字体；Linux 可参考 `fonts-noto-cjk`。

## 测试

```powershell
python -m unittest discover -s tests -v
```

测试覆盖：生成报告、封面占位符填充、封面截断、TOML/JSON 规范、CLI `init` + `build`、`schema` 导出与 `validate` 预检、JSON Schema 一致性、Canvas 绘图、`smartcar` 脱敏示例；以及双入口上游管线的材料角色/目录剪枝/隐私屏蔽、扫描页门禁（含防 Skill 绕过）、本地大纲、上下文包、坏小节自动重生成、有界重试、磁盘缓存与零新 token 记账、本地回环 HTTP 的 OpenAI/Ollama 客户端、真实 PDF/DOCX/PPTX 解析，以及完整 `draft/plan/write → compose → validate → build` 生成并读回 DOCX。纯数据与回环测试在本机无 DOCX/PDF 依赖时也可运行；真实格式、OCR 与 DOCX 集成测试在 CI 安装 `.[dev,pdf,pptx,ocr]` 后完整执行。另含表格/图注/最终消息脱敏、DOCX 元数据清理、上下文过期与手动修改保护、CLI 缺项清单等回归测试。

## 已知限制 / Roadmap

引擎本身已能稳定生成 DOCX，上游管线当前边界见 [docs/draft.md](docs/draft.md#10-当前版本边界)（如 BM25 词法检索、封面模板+正文样式块模式、provenance 需人工核实）。以下排版特性还没有内置：

- 自动目录 / 图表目录；
- 公式（OMML）；
- 代码语法高亮（目前为等宽字体 + 底纹）；
- 参考文献自动编号 / 交叉引用；
- 多栏、自定义页面分节。

欢迎提交 issue 或 PR；这些也适合作为二次开发的方向。

## 贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## License

[MIT](LICENSE)。仓库本身不包含任何学校校徽、学校封面模板或课程设计报告的完整内容；如果你以后自行加入这类素材，请先确认有权公开。
