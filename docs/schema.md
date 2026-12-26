# Schema 约束与本地预检

## 1. Schema 约束是什么

Schema 约束就是一份**机器可检查的数据规则说明书**：写报告内容的人、程序或 AI 必须按规定的字段名、类型和结构提供数据，不符合规则的数据在排版之前就会被拦下。

以 LabReport 的一个表格块为例：

```json
{
  "type": "table",
  "caption": "表 1-1 传感器读数",
  "headers": ["传感器", "读数"],
  "rows": [["SHT20", 25.6], ["AP3216C", 48]]
}
```

Schema 可以明确约束：

- **必填字段**：`type`、`headers`、`rows` 缺一不可；
- **字段类型**：`text` 必须是字符串，`width` 必须是正数，`page_break` 必须是真正的布尔值 `true` / `false`；
- **固定取值**：`type` 只能是 `h1`、`table`、`figure` 等 11 种已知块类型；
- **禁止未知字段**：把 `caption` 拼成 `capton` 会被 `additionalProperties: false` 直接拒绝；
- **数组与数值范围**：表头至少一列、图宽必须大于 0、封面保留段数必须是非负整数；
- **字符串格式**：表格底色等颜色配置必须是 6 位十六进制，例如 `"E7EEF7"`，不带 `#`。

它**不能保证内容真实**：符合 Schema 的段落仍然可能写错实验数据；它也不替代课程要求判断。

## 2. JSON Schema 与本地 Python 校验的关系

本项目提供两层能力，二者共用 `labreport/json_schema.py` 中的同一份规则数据：

| 层 | 形式 | 适用场景 | 是否新增第三方依赖 |
|---|---|---|---|
| **标准 JSON Schema** | `docs/report.schema.json`（Draft 2020-12），或 `labreport schema` 导出的字典 | 外部 `jsonschema` 库、编辑器提示、模型结构化输出或工具参数 Schema | 文件本身无依赖 |
| **本地 Python 校验** | `validate_spec_data(data)`，构建时自动执行 | TOML / JSON / YAML 读入后立刻检查；模型返回数据后做零 token 预检 | 纯 Python 标准库，0 个新依赖 |

本地校验器覆盖导出 Schema 中使用的关键字（`type`、`required`、`properties`、`additionalProperties`、`items`、`minItems`、`minLength`、`minimum`、`exclusiveMinimum`、`pattern`、`const`、`$ref`、`oneOf`），因此本地规则与导出文件保持一致。

此外还有两类 **JSON Schema 不方便单独表达、由本地代码检查**的规则：

1. **跨字段长度关系**：每一行 `rows` 的列数、`widths` 的项数必须等于 `headers` 的列数。这些由 `validate_spec_data` 直接检查。
2. **依赖封面模板和文件系统的规则**：表格总宽是否超过版心、图片是否存在、图片宽度是否超出版心等，由内存构建检查（`check_spec_file` / `labreport validate`）或正式构建检查。

## 3. 省 token 的工作方式

Schema 约束不直接减少正文本身的输出 token，它减少的是**格式错误引起的整篇重试、反复读文件和无效排版循环**：

```text
AI 按 Schema 生成 JSON
      ↓
本地 validate_spec_data()  ← 0 LLM token，毫秒级，不打开 Word
      ↓ 失败：只把简短的字段路径错误交给 AI（如 $.sections[3].rows[1]）
只修对应块 / 字段
      ↓ 通过
labreport validate（内存完整预检：模板版心、图片路径和宽度等，仍不写文件、0 token）
      ↓ 通过
labreport build（本地排版，0 LLM token）
```

异常信息默认只展示**前 8 个问题**以及剩余问题数量，避免一次模型小错误产生几千字工具输出；程序调用者可以从 `SpecValidationError.errors` 取得完整列表。错误路径使用 JSONPath 风格、数组下标从 0 开始，例如 `$.sections[0].capton`。

如果模型支持结构化输出或工具调用，可以把导出的 Schema 作为返回格式约束的基础；如果服务商不支持某些关键字，先按其文档裁剪。即使不调用模型 API，只在提示词中附带 Schema 并要求输出 JSON，再配合本地校验重试，也比让 AI 直接写 OOXML 或 Python 排版脚本稳定得多。

### 关于模型服务商的严格子集

`docs/report.schema.json` 是标准 Draft 2020-12 Schema，包含 `$defs`、`oneOf`、带 `const` 的标签联合，以及 `meta` 的自定义键值规则。部分商业模型的“严格结构化输出”只支持这些特性的子集（例如对 `additionalProperties`、`oneOf` 或可选字段有限制）。

因此：

- 给通用校验器（如 Python `jsonschema`）使用时可直接使用标准文件；
- 接入具体模型 API 前，请先对照服务商文档裁剪 Schema（例如把固定的封面字段列全，或把标签联合转成服务商支持的格式），不要假定所有 Draft 2020-12 关键字都会被模型 API 接受；
- 本项目的核心渲染不绑定任何模型厂商，也不把任何特定 API SDK 作为依赖。

## 4. 命令行用法

### 导出 JSON Schema

```powershell
# 打印到终端
python -m labreport schema

# 写出到文件
python -m labreport schema -o report.schema.json
```

### 免落盘完整预检

```powershell
python -m labreport validate examples/smartcar/report.toml
python -m labreport validate report.toml --cover "我的封面.docx"
```

`validate` 会在内存中执行完整内容组装，因此除了 Schema 检查，还会检查封面尺寸、表格列宽与版心、图片文件是否存在和图片宽度。**它不会写出 DOCX 或 PDF**，成功时只输出一行摘要，例如：

```text
校验通过：174 个内容块（19 个表格、10 幅插图），未写出报告文件
```

### 使用外部标准 JSON Schema 校验器（可选）

LabReport 本身不要求安装 `jsonschema`。如果需要第三方交叉验证 JSON 文件：

```powershell
pip install jsonschema
python -m jsonschema -i report.json docs/report.schema.json
```

TOML 或 YAML 文件先用 `labreport validate` 校验（或自行解析成字典后调用 `validate_spec_data`）。

## 5. Python API

```python
from labreport import (
    SpecValidationError,
    check_spec_file,
    load_spec,
    report_json_schema,
    validate_spec_data,
)

# 只校验已解析的数据：不读图片、不读模板、不写文件
spec = load_spec("report.toml")
try:
    validate_spec_data(spec)
except SpecValidationError as exc:
    print(str(exc))          # 精简摘要，适合直接反馈给模型
    print(exc.errors)        # 完整错误列表，适合程序记录

# 获取一份全新的 Schema 字典；修改返回值不会污染后续调用
schema = report_json_schema()

# 内存完整预检：还检查模板版心、图片路径和宽度，但不写出文件
summary = check_spec_file("report.toml")
print(summary.blocks, summary.tables, summary.figures)
print(summary.missing_placeholders)
```

`SpecValidationError` 继承自 `ValueError`，因此原有捕获 `ValueError` 的代码仍然有效。`build_from_spec()` 在创建 `Report` 和读取图片之前就会先调用 `validate_spec_data()`。

## 6. 严格类型带来的行为变化

为减少配置歧义，接入 Schema 校验后以下写法会被明确拒绝，而不再被悄悄转换：

- `"page_break": "false"` 或 `"body_justify": "false"`（字符串 `"false"` 在 Python `bool(...)` 中会变成 `True`）：现在必须写布尔值 `false`；
- `"cover_paragraphs": true`（Python 中布尔值是整数的子类）：必须是整数；
- 非数值或 `NaN` 的宽度、负数或 0 字号/行距、带 `#` 或非 6 位十六进制的颜色；
- 非字符串的正文 `text` 或项目符号（表格单元格仍允许数字，方便写实验读数）。

可选字段 `caption` 和 `width` 可以省略，也可以在 JSON/YAML 中显式写 `null`（`width` 为 `null` 时按默认 14 cm 处理）。`cover`、`meta`、`style` 为 `null` 时也按未提供处理。
