# 从 PDF / DOCX 等材料生成实验报告（双入口管线）

LabReport 的渲染核心仍然是 `report.toml / report.json → DOCX`。`draft` 管线补上它的上游：**把老师发来的一堆 PDF、Word、PPT、图片和代码，在本地转换成有缓存、可中断续跑、逐节可验证的 `report.json`**。

> 为什么默认让 AI 写 `report.json` 而不是 `report.toml`？因为 `labreport build` 原生支持 JSON，JSON 更容易接受 Schema 约束，也不容易遇到 TOML 多行字符串转义问题。TOML 仍适合人手工编辑；已有 JSON 需要转 TOML 只是本地格式序列化问题。

## 1. 总体架构：一套内核，两个 AI 入口

```text
材料目录（PDF / DOCX / PPTX / 文本 / 代码 / 图片）
        │
        ▼ ① 本地 ingest（0 LLM token）
manifest.json + blocks.json（仅本地留存）+ assets/ + brief.json
        │
        ▼ ② 大纲 outline.json
   ├─ labreport outline（本地标题大纲，0 token）
   └─ labreport plan（AI 规划大纲，1 次小调用，可人工编辑后再写正文）
        │
        ▼ ③ 共享分节上下文包（本地 BM25 检索，0 token）
contexts/<section_id>.json
   ┌────┴───────────────────────────────┐
   │ 入口 A：CLI 直调模型               │ 入口 B：薄 Agent Skill              │
   │ plan / write / draft               │ skills/labreport/SKILL.md           │
   │ OpenAI 兼容 API 或本地 Ollama      │ 宿主 Agent 逐节读上下文写 JSON       │
   └────┬───────────────────────────────┘
        ▼
sections/<id>.json（统一本地校验、宽度规范化、断点缓存）
        │
        ▼ ④ 本地 compose（0 LLM token）
自包含 report.json + assets/ + *_provenance.json
        │
        ▼ ⑤ 本地 validate / build（0 LLM token）
内存预检 → report.docx → 可选 LibreOffice PDF
```

两个入口共用同一套上下文包、同一套小节 JSON 格式、同一个校验器和同一个 `compose` 合成器，不会形成两套行为分叉的实现。

## 2. 当前支持读入哪些材料

| 输入类型 | 格式 | 本地解析方式与限制 |
|---|---|---|
| **PDF** | `.pdf`（需安装 `.[pdf]`） | PyMuPDF 按页提取文字，保留页码；每页非空白字符少于 40 时视为疑似扫描页，若启用 OCR 则对这些页本地 OCR（默认优先 RapidOCR，回退 Tesseract）；同时提取页内嵌入图片，并把该页文字作为图片上下文 |
| **Word** | `.docx` | `python-docx` 按文档原始顺序读取顶层段落和表格（不是先读完所有段落再读所有表格）；标题层级用于本地大纲；OMML 数学字符做线性文本提取（不等于精确 LaTeX）；同时按文档顺序提取 DrawingML 与旧式 VML 图片，记录图注和前后文 |
| **PPT** | `.pptx`（需安装 `.[pptx]`） | `python-pptx` 提取每页文本框和表格，保留幻灯片页码；同时提取幻灯片内图片并以该页文字为上下文 |
| **老 Office** | `.doc`、`.ppt`（含改错扩展名的旧格式文件） | 先按文件头识别真实格式：ZIP 的新格式直接解析；OLE2 旧格式按 **Microsoft Word/PowerPoint COM → WPS COM（实验性）→ LibreOffice `soffice`** 顺序调用本机 Office 转换为 `.docx` / `.pptx` 后解析，转换结果缓存在 `cache/converted/`，原文件不动。转换失败**不中止**：在 `manifest.warnings`、`brief.source_warnings` 与命令行 stderr 给出警告（含手动转 `.docx/.pptx/.pdf/.txt` 或安装 Office 的指引，以及“可能生成空白/缺少依据报告”的提醒），其余材料继续处理 |
| **文本/数据** | `.txt`、`.md`、`.markdown`、`.csv`、`.json` | UTF-8（兼容 BOM）优先、GB18030 回退；Markdown 按 `#` 标题和代码围栏切分，普通文本/代码按约 3000 字符切块，保证后半部分也能被检索命中 |
| **代码** | `.py`、`.c`、`.h`、`.cpp`、`.hpp`、`.java`、`.js`、`.ts`、`.sql` | 只作为只读材料抽取，**默认不会编译、执行或安装其依赖** |
| **图片资产** | `.png`、`.jpg`、`.jpeg`、`.bmp`、`.webp`、`.tif`、`.tiff` | 独立图片、DOCX 内嵌图（DrawingML/VML）、PDF 页内图与 PPTX 幻灯片图统一进入候选资产目录；过滤过小内嵌图标及在至少 5 页重复出现的疑似页眉校徽；重新编码 PNG 以去除 EXIF/文本元数据 |
| **明确不收** | `.exe`、`.bat`、`.ps1`、`.sh`、`.msi` 等可执行/脚本文件 | 列入 `manifest.skipped_files` 拒绝自动读取，防止误执行或二进制进入语料 |

**目录剪枝**：使用 `os.walk` 边遍历边剪枝，直接跳过 `.git`、`node_modules`、`venv/.venv`、`__pycache__`、`dist/build` 以及工作缓存目录本身——不会把几万个依赖文件先收集进内存再截断。

### 图片如何交给 AI（图注上下文 + 可选视觉）

指导书里的拓扑图、接线图、步骤示意和命令截图往往承载正文没写全的关键信息，因此图片不再只是“可选的待插入素材”，而是写作依据的一部分：

1. **本地提取上下文**：`ingest` 按文档顺序记录每张图的 `caption`（图注）、`context_before`（前文）、`context_after`（后文）、`page` 与 `block_anchor`（在原文块中的位置），写入 `assets.json`；`brief.json` 增加 `figure_overview` 供大纲规划参考。
2. **按节选图**：`prepare_contexts` 用 BM25 对本节标题、`goal`、`context_queries` 检索图片描述，并结合检索到的原文块位置做邻近加权，把最相关的公开图片写入 `contexts/<id>.json` 的 `figures`（默认最多 6 张、约 2600 字符）。每项含 `path`、`caption`、`context`，不包含原始文件名。
3. **文本模型**：直接把 `figures` 的图注与上下文放进提示词；提示词要求写步骤、拓扑、接线、配置命令时依据这些图片信息展开，而不是忽略图片只写空泛步骤。
4. **多模态模型（入口 A）**：`write` / `draft` 加 `--vision` 时，把本节 `figures` 对应的本地图片以 base64 一并发送（OpenAI 兼容用 `image_url` data URL，Ollama 用原生 `images` 字段），`--vision-max-images` 控制每节最多张数（默认 4）。视觉输入会增加 token，默认关闭。
5. **宿主 Agent（入口 B）**：Skill 要求先读 `figures`，本节涉及步骤/拓扑/配置/结果时用图像查看工具打开其中 1～4 张本地图片确认内容，再写小节。
6. **隐私与真实性**：`personal` / `sample` 角色的图片不会进入 `figures`；图片里的示例命令、端口和示例输出可以作为材料引用，但图片中他人的运行结果不能写成用户自己的实测结果，缺实测改用描述性表述并在对话中汇报。

### 旧版 Office 文件转换（`.doc` / `.ppt`）

- 先按文件头嗅探：扩展名是 `.doc` 但实际为 ZIP/`.docx` 的文件会直接按 `.docx` 解析，不再误报转换失败；扩展名是 `.docx` 但实际为 OLE2 的文件会按旧格式转换。
- 转换后端按本机可用性依次尝试：**Microsoft Word / PowerPoint COM**（Windows，保真度最高）→ **WPS 文字/演示 COM**（`KWPS.Application` / `KWPP.Application`，实验性，本机未验证兼容性，失败会自动继续）→ **LibreOffice `soffice`**。都没有或都失败时给出明确失败原因。
- 转换时只读打开源文件、关闭宏、在临时目录生成并缓存到 `cache/converted/<sha>_<backend>_v1.<ext>`；转换后只清理**由本次 COM 创建、命令行带 `/AUTOMATION` 标记**的 Office 进程，不会误关用户自行打开的 Office 窗口。
- **转换失败是警告而不是硬拦截**：任务书/指导书等旧格式文件失败时，流程继续，`ingest`、`write`、`compose`、`draft` 会在 stderr 打印警告，`check-sections` 的 JSON 增加 `warnings` 字段，`brief.json` 增加 `source_warnings`；警告包含失败原因、手动另存为 `.docx/.pptx/.pdf/.txt` 或安装受支持 Office 的建议，以及“文档损坏/加密/扫描件时可能只能提取空内容，继续生成可能得到空白或缺少依据的报告”的提示。
- 运行 `python -m labreport doctor` 可检查本机 Word/PowerPoint/WPS/LibreOffice 是否可用（`--no-probe` 只查注册/安装，不实际启动 Office；`--json` 输出机器可读结果）。

### 扫描 PDF 与本地 OCR

**OCR（Optical Character Recognition，光学字符识别）**是把“图片里的文字”识别成“计算机可直接读取的文本”的技术。扫描型 PDF 的每一页本质是一张图片，没有文字层，所以必须借助 OCR 才能把页面内容变成可检索、可写进报告的文本；文字型 PDF 自带文字层，直接读取文字层即可，不需要也不应该 OCR（OCR 反而更慢、更容易认错字）。labreport 的 OCR 全部在本机本地运行，**不消耗 LLM token，也不把图片上传到云端**。

- **RapidOCR（默认优先后端）**：安装 `ocr` extra（`pip install -e ".[ocr]"`）即可使用，自带中英文 ONNX 模型（基于 `onnxruntime`），纯本地 CPU 推理，无需另外安装外部程序或配置 PATH。
- **Tesseract（回退后端）**：本机装有 `tesseract` 及中文语言包（如 `chi_sim`）时可用作回退。
- **默认策略 `--ocr-backend auto`**：优先用 RapidOCR 识别疑似扫描页，识别失败或文字过少时自动尝试 Tesseract；也可显式指定 `--ocr-backend rapidocr` 或 `--ocr-backend tesseract`，或用 `--no-ocr` 完全关闭本地 OCR。识别成功的页在 `blocks.json` 中标记为 `extraction: "ocr"` 并记录 `ocr_engine`。文字型 PDF 直接读文字层，不会触发 OCR。
- 如果**任务书或评分标准**存在未识别页，或者某份非个人信息 PDF **整份都没抽出文字**：
  - `write`（AI 写正文）默认拒绝运行；
  - 即使你绕开 `write` 手写小节，`check-sections` 会把 `source_issues` 列入并判为未就绪，`compose` 也会拒绝合成；
  - 必须提供文字版、完成 OCR，或由用户明确确认后加 `--allow-incomplete-sources`。这条防线对双入口都生效。
- 旧版 Office 转换失败、单个文件解析异常等属于**非阻断警告**（`warnings`），不会阻止生成，但会在 `check-sections`、`brief.json` 和命令行中明确提示。

### 手动转换时的替代格式（`.pdf` / `.txt`）

没有可用 Office 时，用户可以把旧文档另存为允许格式后放回材料目录，管线按以下方式处理：

| 替代格式 | 处理方式 | 能保留什么 | 主要损失 / 注意 |
|---|---|---|---|
| `.docx` / `.pptx` | 直接解析（最高保真） | 段落/表格顺序、标题层级、内嵌图片及图注前后文 | 无 |
| 文字型 `.pdf` | PyMuPDF 按页提取文字并保留页码，同时提取页内图片及该页文字上下文 | 正文、页码、图片 | 表格会退化为按行文本，不保留单元格结构；多栏阅读顺序可能需人工校对 |
| `.pdf`（扫描型） | 每页非空白字符少于 40 时本地 OCR（默认优先 RapidOCR，回退 Tesseract） | OCR 文本、页内图片 | OCR 可能有识别误差（尤其是命令、IP、公式符号）；若 OCR 后仍无法识别且属于任务/评分 PDF，未解析页仍会触发来源门禁 |
| `.txt`（仅适合原本就是纯文本的记录，不建议把 Word 转成它） | 按 UTF-8（兼容 BOM）/GB18030 直接读取，约 3000 字符切块 | 纯文字 | 在“另存为 txt”时图片、表格结构与标题样式已经丢失，任何后续识别工具都无法补回；本地大纲可能退回默认 5 节结构 |

因此手动转换优先级建议：**`.docx`/`.pptx` > 文字型 `.pdf`**；扫描件可直接保留为 PDF 由本地 OCR 识别，或使用文字版。`.txt` 仍可直接作为输入读取（例如原本就是纯文本的实验记录），但不再建议把 Word 指导书转成 `.txt`。

## 3. 安装可选解析依赖

核心包仍只要求 `python-docx` 和 `Pillow`；直调 LLM 的 HTTP 客户端也是纯标准库实现，**不需要安装 OpenAI SDK**。

```powershell
# PDF 材料：
pip install -e ".[pdf]"
# PDF + PPTX + 本地 OCR（RapidOCR）材料：
pip install -e ".[pdf,pptx,ocr]"
# 再加 YAML 规范支持：
pip install -e ".[yaml,pdf,pptx,ocr]"
```

扫描 PDF 的本地 OCR 默认使用 RapidOCR（`ocr` extra，纯 pip 安装、自带中英文模型），无需安装外部程序；若同时装有 Tesseract（含 `chi_sim` 语言包），可作为回退后端。运行 `python -m labreport doctor` 可查看当前 OCR 与 Office 转换后端是否可用。

## 4. 入口 A：命令行直调 OpenAI 兼容 API 或本地 Ollama

### 4.1 配置模型与密钥

**API Key 只从环境变量读取**，不提供把密钥写在命令行上的参数（避免进入 shell 历史或进程列表）。

OpenAI 兼容接口（OpenAI、DeepSeek、通义兼容接口、GLM、SiliconFlow、Ollama `/v1` 等，具体模型名与接口地址以服务商为准）：

```powershell
$env:LABREPORT_API_KEY = "你的密钥"
$env:LABREPORT_BASE_URL = "https://你的服务商兼容地址/v1"
$env:LABREPORT_MODEL = "你选择的模型名"

python -m labreport draft "MATERIAL_DIR" --workdir "WORK_DIR" -o "OUT_DIR/report.json"
```

本地 Ollama（使用原生 `/api/chat`，默认 `response_format=json_schema`，直接传入 JSON Schema 约束）：

```powershell
python -m labreport draft "MATERIAL_DIR" --workdir "WORK_DIR" --provider ollama --model "你的本地模型名" -o "OUT_DIR/report.json"
```

常用模型参数：`--base-url`、`--temperature`、`--max-tokens`、`--timeout`、`--response-format json_object|json_schema|prompt`、`--no-cache`。

> 服务商兼容性提示：OpenAI 兼容模式下默认 `response_format` 是较通用的 `json_object`；选择 `json_schema` 时按 OpenAI 的 `json_schema` 请求格式发送（`strict: False`）。如果某服务商不支持该字段，用 `--response-format json_object` 或 `prompt`（只在提示词里给 Schema），本地仍有完整校验兜底。Ollama 原生接口默认把 Schema 作为 `format` 传入。

### 4.2 推荐分阶段运行（先审大纲，再花正文 token）

```powershell
# 1. 本地解析（0 LLM token）
python -m labreport ingest "MATERIAL_DIR" --workdir "WORK_DIR"

# 2. AI 规划大纲（只产生一次小规划调用）
python -m labreport plan --workdir "WORK_DIR"
#    也可以完全不用 AI 规划，走本地大纲（0 token）：
#    python -m labreport outline --workdir "WORK_DIR"

# 人工检查并按需修改 WORK_DIR/outline.json 后，若改过则刷新上下文包：
python -m labreport context --workdir "WORK_DIR"

# 3. 逐节生成正文（只写缺失或未通过校验的小节）
python -m labreport write --workdir "WORK_DIR"

# 4. 本地合成、预检与排版
python -m labreport compose --workdir "WORK_DIR" -o "OUT_DIR/report.json"
python -m labreport validate "OUT_DIR/report.json"
python -m labreport build "OUT_DIR/report.json" --pdf
```

也可以一步完成 `draft`：

```powershell
# AI 规划大纲 + AI 写各节 + 本地合成 report.json
python -m labreport draft "MATERIAL_DIR" --workdir "WORK_DIR" -o "OUT_DIR/report.json"

# 本地标题大纲（省掉规划调用）+ AI 写各节
python -m labreport draft "MATERIAL_DIR" --workdir "WORK_DIR" --local-outline

# 纯本地准备（连规划模型都不调），准备完交给 Skill 或人工写正文：
python -m labreport draft "MATERIAL_DIR" --workdir "WORK_DIR" --local-outline --plan-only
```

### 报告格式从哪里来（无模板时的通用性设计）

默认的 `draft` / `plan` 会调用模型，让 AI **根据材料内容自己设计报告格式**：单次实验报告、多次实验合集还是课程设计报告，章节顺序、层级和粒度都由内容决定。`brief.json` 里的 `content_overview`（各文件的标题与“实验目的/实验原理/实验内容/上机任务”等小节标签）就是给规划器判断内容结构的压缩依据，不是全量语料。

需要 0 token 时，`outline` / `draft --local-outline` 用本地确定性规则兜底，按以下顺序取结构：

1. 材料里有“模板/封面/cover/template”角色的 DOCX，且含 ≥4 个标题 → 采用模板标题；
2. 任务/评分文件里有 ≥4 个标题，且不像“实验一：…”“实训二 …”这类实验名称 → 采用任务标题；
3. 否则 → 使用内置通用默认结构（5 节，不带特定专业色彩）：**实验目的 / 实验原理 / 实验步骤 / 结果分析 / 总结心得**。

内置默认结构只是零 token 兜底，不是强制格式：宿主 Agent 或人工都可以直接改写 `outline.json` 后再 `context`。

**封面默认不生成**：不传 `--cover`、`student.json.cover` 和 `outline.json` 的 `cover` 都为空时，`compose` + `build` 直接输出正文第一页（A4、页码从 1 开始、首页无额外分页）。只有明确传入 `--cover` 或在 `student.json` / 大纲里写了 `cover` 路径时才生成封面并在本地填入学籍占位。已存在的 `outline.json` 默认不被覆盖，想按新规则重建时加 `--force-outline`。

## 5. 入口 B：宿主 Agent 薄 Skill（使用现有 Agent 额度）

仓库附带标准 Skill 文件：

```text
skills/labreport/SKILL.md
```

把 `skills/labreport` 复制到你所用 Agent 的 skills 目录（或按其 Skill 导入方式加载），确保该环境已安装 `labreport` 命令与所需 PDF extra。支持的 Agent 只要具备读文件、写文件和运行本地命令能力即可按此流程工作。

它与 S1xycat/lab-report-writer 一类重型 Skill 的不同点：

- **不加载长篇参考资料链**：核心约束直接内联在短小 `SKILL.md` 中，不为每个环节读多个长 Markdown 文档。
- **不给 Agent 原始语料海洋**：Python 本地完成解析和 BM25 检索，Agent 每次只读一个 `contexts/<id>.json`（几千到一万字符左右），不读全量 `blocks.json`。
- **小节文件即检查点**：Agent 用文件写入工具直接写 `sections/<id>.json`，不在聊天回复里把正文再打印一遍；`check-sections --json` 精确列出 `missing` 和 `invalid` 的文件。
- **不主动跑代码/搭环境截图**：默认只读材料，不执行项目工程、不自动安装依赖；用户要求代跑时是单独授权环节。
- **排版返工零模型**：字体、封面、样式、宽度问题全部改本地参数并重新 `compose`，不调用任何 AI。

`usage.jsonl` 只记录**入口 A（本地程序直调 API）**的用量；入口 B 的 token 由宿主 Agent 自己的计费系统记录，本地脚本无法读取宿主订阅内部精确 token 数，但可通过上述读取约束控制上下文规模。

## 6. Token 节省机制与缓存语义

### 6.1 六层省 token 设计

1. **本地抽取与本地 OCR**：文字/表格提取和 RapidOCR/Tesseract 本地运行不花 LLM token。
2. **本地候选简报 `brief.json`**：规划大纲时不把所有代码、数据、全文课件塞进规划提示；只给角色分类、格式/提交线索和高优先级要求摘录（有字符预算）。范文完整文本与个人信息默认排除。
3. **本地 BM25 分节检索**：写每个小节时只检索与该节标题、`goal`、`context_queries` 和要求文本相关的原文块，并按字符预算截断（默认 9000 字符），不把整份教材或整工程代码重发 N 次。
4. **标题本地生成、正文只写内容块**：模型每节只输出 `p/table/figure/...`，不重复输出整棵章节标题树，也不写 DOCX 代码。
5. **有界逐节重试且不回传长坏答案**：内容/Schema 校验失败默认最多额外重试 1 次（`--max-retries`）；重试提示只附带简短校验错误，**不回传上一版长错误全文**。网络/鉴权 `LLMError` 不做模型内容重试，已完成的其它小节已安全写盘。
6. **排版与样式问题零模型**：表格/图片超宽先在本地按封面版心等比收窄；其他样式问题改 `[style]` 或 `compose --style` 重新 `build` 即可，不触发正文生成。

### 6.2 磁盘响应缓存与 `force` 的关系

`labreport` 的直调客户端把成功响应缓存在：

```text
WORK_DIR/cache/llm/<sha256>.json
```

缓存键由模型、接口地址、温度、最大 token、消息列表、Schema 和阶段名共同哈希决定；**不包含 API Key**。每条调用日志写入 `WORK_DIR/usage.jsonl`：

- `cache_hit: false`：真实请求了模型，记录本次 `prompt_tokens`、`completion_tokens`、`total_tokens` 和耗时；
- `cache_hit: true`：本次**新消耗模型 token 为 0**（日志里的 `prompt_tokens/total_tokens` 写 0，`source_total_tokens` 记录当初首次生成时的 token 数供参考）。

因此：

- 普通续跑 `write` 会跳过已通过本地校验且上下文未变的小节（0 调用）；每个小节的上下文包带有 `context_hash`，`write` 同时把生成时的小节哈希记入 `section_hashes.json`。当原始材料、`facts.md` 或大纲变化导致上下文变化时：**未手动改过的小节自动重生成**；**你手动改过的小节会被保留并提示**，需要覆盖时显式加 `--force-sections`。
- 坏的小节文件会被识别并重新生成，不会盲目信任磁盘上的坏 JSON；
- 即使使用 `--force` 重写小节，只要提示词和参数**完全没变**，仍会命中磁盘缓存、不重复花 token；只有用户显式加 `--no-cache` 才强制绕过缓存重新请求；
- 修改某个单元的 `outline.json` 或相关原文/上下文后，只有提示词发生变化的单元对应新缓存键，其它未变化单元的响应仍能复用。

### 6.3 工作目录与断点结构

```text
WORK_DIR/
├── manifest.json            # 文件角色、哈希、跳过原因、未解析页；注意不要把整个目录加入 git
├── blocks.json              # 全量本地抽取块（供脚本检索，不建议直接交给模型阅读）
├── brief.json               # 精简规划简报（含 figure_overview）
├── assets.json              # 图片资产：图注/前后文/页码/角色/public 标记
├── outline.json             # 大纲与 requirements（存在时默认不覆盖，保护人工编辑）
├── student.json             # 本地封面/学籍信息，仅非空字段在 compose 时合并
├── facts.md                 # 可选真实实验事实；# 注释行不送模型，其余行送入相关提示
├── asset_notes.md           # 可选图片内容说明（如 `assets/asset_001.png = 温度超限截图`）
├── assets/                  # 本地规范化后的候选图片
├── contexts/<id>.json       # 双入口共享的单小节材料包
├── sections/<id>.json       # 已通过本地校验的单小节内容
├── section_hashes.json      # 各小节的上下文哈希与生成时内容哈希（过期检测与手动修改保护）
├── errors/<id>.json         # 小节超过重试上限时的错误记录（不会覆盖上一份好的小节文件）
├── cache/                   # 按文件哈希的抽取缓存、按提示哈希的 LLM 响应缓存
├── usage.jsonl              # 直调 API 模式的新 token 用量记录
└── report.json              # 默认本地合成结果（也可用 -o 指定其它目录）
```

**安全提示**：工作目录包含原材料文字和发给模型的提示上下文。不要把 `WORK_DIR` 提交到公开 git 仓库——`.gitignore` 已默认忽略 `.labreport-work/` 和 `*_labreport_work/`，自定义目录名时也请自行排除。用完敏感材料后由用户自行清理本地缓存。

## 7. 隐私与敏感信息策略

- **个人信息文件隔离**：文件名识别为 `personal` 的材料（如 `个人信息.md`）在本地建索引，但默认**不进入 `brief.json` 和 `contexts`**。
- **封面学籍只在本地合并**：模型提示里只带 `public_meta`（题目、课程名等非个人学籍字段）；姓名、学号、班级、教师、学校等来自 `student.json` 的非空值在本地 `compose` 时合并进 `report.json`。
- **原始图片文件名不进上下文**：`allowed_assets` 与 `figures` 只给规范化后的路径（如 `assets/asset_001.png`）、像素尺寸、图注与上下文，防止 `张三_实验报告.png` 之类的原文件名泄露姓名；`personal` / `sample` 角色的图片不会进入 `figures`。文档内嵌图的图注/上下文来自公开任务材料；独立图片没有上下文时由用户写在可选的 `asset_notes.md` 中。薄 Skill 的宿主只查看 `figures` 中列出的公开图片；直调 API 加 `--vision` 时这些公开图片会被发送给所选模型服务商。
- **二次脱敏防御**：送入提示词的原文摘录、表格单元格（含按列分隔的“姓名/学号/手机号”等标签值）、来源文件名前缀（`张三_任务书.pdf` 之类）、图片图注与前后文都会正则遮盖邮箱、手机号、12～18 位长编号以及 `姓名：`、`学号：` 等显式标签后的值；在调用模型前还会对最终消息做一次统一脱敏检查（base64 图片数据保持原样）。正则脱敏不是绝对保证；**如果材料含商业机密或未公开个人信息，建议直接用本地 Ollama，或先人工检查 `brief.json` 和一个 `contexts/*.json`**。直调云端 API 会把选中的摘录发送给对应服务商。

## 8. 数据真实性、provenance 与学术规范

与默认生成“合理模拟数据并在正文隐去来源”的做法相反，本管线的默认提示和 Skill 规则要求：

- 优先使用用户提供的真实数据/日志和本地材料中的事实；
- **正文不写缺失占位**：缺本人实测数据、截图或参数时，不在正文或表格单元格写 `【待补充…】` 等字样，也不写“请用户填写”；改用描述性表述（预期现象、判定标准、操作要点、原因分析，或注明“按实验要求/参考示例/预期结果”的说明）把内容写完整；
- **不冒充本人实测**：描述性内容用预期、参考、示例或规范要求的语气，不得把未发生的测量写成“我测得/本次实测结果为”；`write` 会在本地拒绝新输出的 `【待补充…】` 占位并触发有界重试；
- **缺项只在对话/溯源中暴露**：缺失的真实数据写入 `unresolved_questions`（不渲染进 DOCX），并汇总到 `*_provenance.json`；CLI/宿主 Agent 在对话框里向用户列出缺了哪些数据与材料，由用户决定是否补充；
- **心得默认由 AI 代写**：实验心得/总结体会由 AI 以学生第一人称口吻结合本实验步骤、难点和收获撰写，不写个人心得占位，也不编造过于具体的虚构事故或他人评价；
- 合成报告时在 `report.json` 旁生成 `*_provenance.json`，汇总各小节自报的 `mode`、`source_block_ids` 与待确认问题。

**边界说明**：`provenance` 中的 `mode` 与来源编号部分来自模型自报，本地脚本可以验证字段格式，但不能像数学证明一样保证模型没有在 prose 中幻觉事实。因此 README/SKILL 均明确要求交付前由使用者对照真实实验核实；正式提交实验报告必须基于真实实验过程。

## 9. Python API 简表

```python
from labreport import (
    LLMConfig,
    compose_workspace,
    draft_workspace,
    validate_outline,
    validate_section_for_unit,
)
from labreport.llm import CachedLLMClient, make_transport_client
from labreport.ingest import ingest_workspace
from labreport.draft import plan_workspace, prepare_contexts, write_workspace, check_sections

# 低层分阶段（双入口共用）
ingest_workspace("MATERIAL_DIR", "WORK_DIR")
outline = plan_workspace("WORK_DIR", cached_llm)   # 已有 outline.json 时默认直接复用
prepare_contexts("WORK_DIR")
write_workspace("WORK_DIR", cached_llm)             # 需要把图片发给多模态模型时加 vision=True
# write_workspace("WORK_DIR", cached_llm, vision=True, vision_max_images=4)
compose_workspace("WORK_DIR", output_json="OUT_DIR/report.json")

# 或在自建程序中通过缓存客户端直调
cfg = LLMConfig(provider="ollama", model="local-model")  # OpenAI 兼容则 provider="openai" 并配 base_url
client = CachedLLMClient(make_transport_client(cfg), "WORK_DIR")
```

`SpecValidationError`、字段错误和来源门禁错误均继承 `ValueError`（模型网络/HTTP 错误为 `RuntimeError` 子类 `LLMError`），CLI 统一转换为简短中文错误并以退出码 `1` 结束。

## 10. 当前版本边界

- **本地上游已支持 PDF/DOCX/PPTX/文本/代码**，但复杂多栏 PDF 的阅读顺序、跨页合并单元格表格、Word 文本框深层排版与复杂数学公式语义仍可能需要人工校对。OMML 公式目前只做线性字符提取；成稿中原生 OMML 公式块仍未加入引擎，可用 PNG 公式图配合 `figure`。
- **检索是本地 BM25 词法检索**（中文单字+双字、英文标识符），零嵌入 API 成本；对于措辞差异很大但语义相近的要求，检索可能漏召回。可通过给 `outline.json` 补充 `context_queries` 解决。图片筛选同样是词法检索 + 原文位置邻近加权，图注缺失或措辞差异大时可能漏选，可在 `asset_notes.md` 补充图片说明。
- **纯文本模型不能直接“看”图**：默认只把图注与上下文交给模型；要理解无图注截图中的细节，入口 A 需使用支持视觉的模型并加 `--vision`，入口 B 需宿主 Agent 具备图像查看能力。视觉理解仍可能出错，重要拓扑/命令应由用户核对。
- **封面与正文样式仍是“封面模板 + 引擎样式块”模式**，尚不是把任意学校 DOCX 的正文表格逐格保留填充的模板克隆器；需要模板指定封面字段时给封面加占位符。
- **尚未做评分表逐项语义打勾**：`requirement_ids` 与 `provenance` 提供了追踪基础，但最终“每项评分要求是否写得足够好”仍需用户审阅或后续单独的评分对照工具检查。
- **真实 PDF/DOCX/PPTX 解析测试与全链路 DOCX 测试**已纳入测试套件并在 CI 安装 `.[dev,pdf,pptx]` 后运行；在不具备这些可选依赖的本机环境会明确显示 `skipped`，而不是伪造通过。

## 11. 低步骤工作流（分节成本优化）

面向宿主 Agent 的分节流程做了以下调整，目标是减少“环境探测、重复读 context、逐页看图、反复 compose”的步骤与上下文：

- **`labreport capabilities --json`**：一次返回版本、默认样式、`style_presets.cn_report_12pt`、`outline.layout` 字段、`check_report` 命令、自动发现的 LibreOffice Kit / soffice 路径、禁止事项。Agent 不再需要读项目源码或探测 Office。
- **`brief.json.material_facts`**：在本地抽取阶段附加 `data_previews`（CSV/日志预览与行数）、`code_outline`（函数/类、常量、import、预览）、`template_fields`（封面 `{{key}}` 占位符），均经隐私脱敏并限长。Agent 无需逐个打开原始数据/代码/封面。
- **`contexts/<id>.compact.json`**：去掉 `outline_digest_headings`、长 `rules`、完整资产元数据，只保留写作所需字段（`headings`、`subheadings`、`goal`、`requirements_text`、`material_excerpts`、`figures`、`allowed_asset_paths`、`user_facts`、`source_warnings`）。完整版 `contexts/<id>.json` 仍保留供 `write`/排查使用。
- **合并章节（`subheadings`）**：`make_local_outline` 在多章文档中把同一 H1 下的多个 H2 合并成一个写作单元，单元带 `subheadings`；`section` 的 `blocks` 必须用 `h2/h3` 原样写出这些子标题（`validate_section_for_unit` 校验齐全、顺序、无额外标题），`compose` 直接输出。单 H1 文档与旧的每节一个标题模式保持兼容。
- **`outline.layout`**：可声明 `min_body_pages`/`max_body_pages`/`target_body_pages`/`cover_pages`/`numbering`/`h1_page_break`。本地大纲默认 `h1_page_break=false`；`compose` 会把它写入 h1 块，避免每章另起一页导致超页；`finalize` 自动把它作为 `check-report` 的页数/编号参数。
- **`outline.style` + 预设**：任务书要求 12pt/1.5 倍/24pt 等样式时，把 `capabilities.style_presets.cn_report_12pt` 写进 `outline.json.style` 一次；`finalize`/`check-report` 以 `--spec` 的 style 为准，无需每次重复命令行样式参数。
- **`labreport finalize --workdir ... --docx ... --json`**：一次完成 `compose → validate → build → check-report`，自动发现 LibreOffice Kit 并输出合并 JSON（`ok`、页数、issues/warnings、`unresolved_questions`）。Skill 规定 `ok=true` 即结束验收，不再渲染 PDF/逐页看图；有 issues 时只改被点名的 section/style/layout，最多重跑一次。
- **字符预算提示**：当 `outline.layout` 给出 `target_body_pages`/`max_body_pages` 时，`prepare_contexts` 按约 850 字/页给每个单元的 `context.budget` 计算 `target_chars`/`max_chars`（合并章节按子节数加权）；`check-sections` 返回 `char_counts` 与 `over_budget` 列表。预算只用于写作前提示与定位，不会在 compose 中静默截断正文。
- **Skill 约束**：禁止读源码、禁止 Word COM、禁止常规逐页看图、禁止读 `blocks.json`/全部 contexts；只读 `brief.json`、`outline.json` 与 `compact` 上下文；步骤预算 55–60 步。
