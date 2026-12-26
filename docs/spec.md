# 内容规范与版式参数

内容文件支持 `.toml`（推荐，Python 标准库即可读取）、`.json` 和 `.yaml` / `.yml`（需要额外安装 PyYAML：`pip install -e ".[yaml]"`）。顶层必须是表 / JSON object：

```toml
cover = "cover.docx"          # 可选；相对内容文件所在目录（不写时默认不生成封面，直接输出正文）
cover_paragraphs = 44         # 可选；只保留模板前 N 段
output = "report.docx"        # 可选；默认 report.docx
meta = { ... }                # 可选；也可用 [meta] 表
style = { ... }               # 可选；也可用 [style] 表

[[sections]]                  # 必填，非空数组
type = "h1"
text = "1  概述"
```

路径解析规则：内容文件里的 `cover`、`figure.path`、`output` 都相对内容文件所在目录；命令行参数 `--cover` / `-o` 则相对当前工作目录。`meta` 的键不会被校验，可以自定义占位符。

## 内容块

每个 `[[sections]]` 必须包含 `type`；只允许下列类型和字段。未知类型 / 字段会直接报错并指出第几个块。

| `type` | 字段 | 说明 |
|---|---|---|
| `h1` | `text`、`page_break`（可选，默认 true） | 一级标题（黑体三号居中）。正文中的第一个一级标题不会额外制造空白页；后续一级标题默认另起一页。`page_break = false` 可关闭。 |
| `h2` | `text` | 二级标题（黑体四号） |
| `h3` | `text` | 三级标题（黑体小四） |
| `p` | `text` | 正文段，首行缩进 2 字符 |
| `plain` | `text` | 正文段，无首行缩进（用于注释、说明等） |
| `ref` | `text` | 参考文献条目：悬挂缩进 0.75cm，行距 1.25 |
| `bullets` | `items`（字符串数组） | 项目符号列表，每项一个 `•` 段落 |
| `table` | `headers`、`rows`；可选 `caption`、`widths` | `rows` 是二维数组；`widths` 是 cm 数组，缺省则等分版心宽度 |
| `figure` | `path`；可选 `caption`、`width` | `path` 相对内容文件；`width` 默认 14 cm |
| `code` | `text` | 代码块；保留换行，tab 替换为 4 个空格 |
| `pagebreak` | — | 分页符 |

`h1` 的 `page_break` 只在非第一个正文块、或显式关闭/开启时生效。指定了 `cover` 时第一个正文块会被放到封面之后的新页；未指定 `cover` 时默认不生成封面，正文从第 1 页直接开始。

### 行内标记

`p`、`plain`、`ref`、`bullets` 和表格单元格支持：

- `**加粗**`
- `` `等宽代码` ``

`**加粗**` 内可以包含 `` `代码` ``；反引号内的 `**` 视为普通字符。标题、图注、表注不做行内标记解析。段落中出现长度超过 12 个字符的行内代码时，该段自动改为左对齐，避免两端对齐把行内空格拉得很开；可用 `[style] left_align_long_code = false` 关闭。

### 表格

```toml
[[sections]]
type = "table"
caption = "表 1-1  主要硬件资源"
headers = ["模块", "接口", "作用"]
widths = [3.6, 3.6, 7.4]
rows = [
  ["Hi3861V100", "WiFi / UART / I2C", "联网、采集、显示与调度"],
  ["STM32G030", "PWM / 编码器 / USART", "电机驱动、测速、测距"],
]
```

- 表格自动加细边框；表头加浅色底纹并加粗；表头在跨页时自动重复；每一行不允许被分页拆开。
- `widths` 之和不能超过版心宽度（页面宽度减去左右页边距），否则报错。缺省时等分。
- 表题在表格上方，使用 9pt 宋体、居中。
- 单元格文本支持行内标记；换行会被折叠为空格。

### 图片

```toml
[[sections]]
type = "figure"
path = "figures/architecture.png"
caption = "图 1-1  系统总体架构图"
width = 14.0
```

- 图片出现在内容流中，居中；`width` 单位 cm，默认 14 cm；超过版心宽度会报错。
- 图注在图下方，9pt、居中。`caption` 可省略。
- 图片路径不存在时会报错，并给出完整路径。

### 代码

```toml
[[sections]]
type = "code"
text = '''
static void main(void)
{
    PCF8574_Init();
}
'''
```

每一行是独立段落，带浅灰底纹，Consolas 8.5pt。TOML 中请使用字面量字符串 `'''...'''` 写代码，避免反斜杠转义问题。

## 封面占位符

如果封面里有 `{{key}}`，构建时会用 `[meta]` 的值替换：

| 键 | 含义 |
|---|---|
| `report_title` | 报告题目 |
| `course_name` | 课程名称 |
| `course_code` | 课程编号 |
| `student_name` | 学生姓名 |
| `student_id` | 学号 |
| `class_name` | 班级 |
| `teacher_name` | 指导教师 |
| `submit_date` | 提交日期 |
| `school_name` | 学校名称（内置封面放在封面页脚） |

规则与限制：

- 替换按 run 进行，这样可以保留封面字段的下划线和字体。**请不要在 Word 里把占位符拆成多个 run**；如果编辑后占位符失效，重新输入成一个 run，或直接在封面里手动写内容。
- 扫描范围包括正文段落、表格单元格、以及模板中**已存在**的页眉 / 页脚。不会主动创建页眉页脚部件（这是为了避免影响首次出现的页脚行为）。
- 未被 `meta` 填写的占位符保持原样，命令行会输出提示。
- 占位符之外的内容（校徽、学校名称、封面表格）完全来自你的模板。

## 封面模板与页码

- 模板只应包含封面。若模板后面还带要求页，用 `cover_paragraphs = N`（命令行 `--cover-paragraphs N`）只保留前 N 个段落，其余内容会被删除。
- 模板最后的段落如果已经包含分页符，构建器不会再额外加一页。
- 页码、页眉页脚和页面尺寸沿用模板。仓库自带的 `templates/cover.docx` 使用 `titlePg` 隐藏封面页脚，默认页脚是 `PAGE` 域，页码从 0 开始，所以正文第一页显示「1」。
- 需要正文从 1 开始、封面不显示页码时，请确保模板有对应的页脚 / 页码设置；本工具不会修改这些设置。
- 不建议在封面模板里使用多个分节；当前构建器把模板的第一个分节当作整个报告的分节。

## 样式参数

`[style]` 中只能出现下列字段；未写出的值使用默认值。数值单位为 pt（字号、段前段后、首行缩进），行距是倍数。

| 字段 | 默认值 | 说明 |
|---|---|---|
| `body_font` | `宋体` | 正文 / 表格 / 图表的中文字体 |
| `latin_font` | `Times New Roman` | 英文与数字字体 |
| `heading_font` | `黑体` | 各级标题中文字体 |
| `code_font` | `Consolas` | 代码字体 |
| `body_size` | `10.5` | 正文字号（五号） |
| `body_line_spacing` | `1.5` | 正文行距倍数 |
| `body_first_line_indent` | `21.0` | 正文首行缩进（2 字符 = 21pt） |
| `heading_line_spacing` | `1.5` | 标题行距 |
| `h1_size` / `h2_size` / `h3_size` | `16` / `14` / `12` | 三号 / 四号 / 小四 |
| `h1_space_before` / `h1_space_after` | `12` / `12` | 一级标题段前 / 段后 |
| `h2_space_before` / `h2_space_after` | `10` / `4` | 二级标题段前 / 段后 |
| `h3_space_before` / `h3_space_after` | `8` / `3` | 三级标题段前 / 段后 |
| `caption_size` | `9.0` | 图注 / 表注字号 |
| `caption_space_before` / `caption_space_after` | `4` / `8` | 题注段前 / 段后 |
| `table_size` | `9.0` | 表格文字字号 |
| `code_size` | `8.5` | 代码块字号 |
| `inline_code_size` | `9.5` | 行内代码字号 |
| `code_background` | `F2F2F2` | 代码底纹颜色（不带 `#`） |
| `table_header_fill` | `E7EEF7` | 表头底纹颜色 |
| `table_border_color` | `808080` | 表格边框颜色 |
| `body_justify` | `true` | 正文是否两端对齐；`false` 为左对齐 |
| `left_align_long_code` | `true` | 长行内代码段落自动左对齐 |
| `long_code_threshold` | `12` | 触发自动左对齐的代码字符数阈值 |

示例：

```toml
[style]
body_size = 12.0
body_line_spacing = 1.5
body_first_line_indent = 24.0
heading_line_spacing = 1.0
h1_size = 18.0
table_header_fill = "DCE6F1"
left_align_long_code = false
```

## 错误与校验

`load_spec()` 读取数据后，构建器会先执行 Schema 与跨字段校验，再创建文档对象。校验失败会尽早给出带路径的上下文：

- 未知顶层字段 / 块类型 / 块字段；
- `sections` 为空，或 `headers`、`rows` 不是数组；
- 字段类型不符（如把布尔配置写成字符串 `"false"`）、颜色不是不带 `#` 的 6 位十六进制；
- 每行表格列数与 `headers` 不一致、`widths` 长度不一致或总宽度超过版心；
- 图片路径不存在、宽度不是正数或宽度超过版心；
- 内容规范格式不支持、TOML/JSON/YAML 语法错误。

`caption` 和 `width` 可省略或设为 `null`（`width` 为 `null` 时使用默认 14 cm）。错误路径形如 `$.sections[0].rows[1]`，CLI 以简短的「错误：...」形式输出并返回退出码 `1`，不打印默认长堆栈。

不写出 DOCX 的完整预检可用 `labreport validate 规范文件`；标准 JSON Schema 可通过 `labreport schema -o report.schema.json` 导出，或直接读取仓库中的 [`report.schema.json`](report.schema.json)。详见 [schema.md](schema.md)。
