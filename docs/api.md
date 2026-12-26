# Python API

> 需要从 PDF/DOCX 等原始材料目录开始（而不是已有 `report.toml`）时，使用新的上游管线：`ingest_workspace`、`make_local_outline` / `plan_workspace`、`prepare_contexts`、`write_workspace`、`compose_workspace` 或一步式 `draft_workspace`，以及与入口 B 共用的 `check_sections`。完整接口和双入口说明见 [draft.md](draft.md)。

## `Report`

```python
from labreport import Report

r = Report(
    cover="cover.docx",       # 显式封面路径；低层 Report() 默认 None 时仍生成通用封面（除非 no_cover=True）
    no_cover=False,           # True 时不生成封面，直接输出正文第一页（不可与 cover 同时传）
    meta={...},               # 填充封面 {{placeholder}}
    style={...},              # 或 StyleProfile(...)；覆盖默认版式
    keep_cover_paragraphs=None,
)
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `cover` | `None` | 封面 DOCX 路径。`build_from_spec` / CLI `build` 中不指定则不生成封面；低层 `Report()` 在 `cover=None` 且 `no_cover=False` 时由 `create_cover_document()` 创建通用封面。 |
| `no_cover` | `False` | True 且未给 `cover` 时创建纯正文文档（A4、页码从 1 开始、首页不加分页符），不填封面占位符。 |
| `meta` | `None` | 封面占位符的替换值。会写入文档属性 `title`（`report_title`）和 `author`（`student_name`）。 |
| `style` | `None` | `StyleProfile` 实例或 `[style]` 字典；未知字段报错。 |
| `keep_cover_paragraphs` | `None` | 保留模板前 N 个顶层段落作为封面，删除其余内容。 |

属性：

- `r.doc`：底层 `python-docx` 的 `Document`，可继续做高级编辑。
- `r.profile`：当前的 `StyleProfile`。
- `r.missing_placeholders`：封面上未找到对应 `meta` 值的占位符集合。
- 保存前会清理 `python-docx` 模板自带的默认元数据（作者、备注、2013 年创建时间等），仅保留 `meta` 中指定的 `report_title` / `student_name` 并把创建/修改时间设为当前时间。

### 内容方法

```python
r.h1("1  概述")               # 默认另起一页；page_break=False 可关闭
r.h2("1.1  小节")
r.h3("1.1.1  细节")
r.p("正文，支持 **加粗** 与 `行内代码`。")
r.plain("不缩进的说明文字")
r.ref("[1] 参考文献条目")
r.bullets(["第一点", "第二点"])
r.table("表 1-1  示例", headers=["A", "B"], rows=[["1", "2"]], widths=[5, 9])
r.figure("figures/arch.png", "图 1-1  架构", width=14.0)
r.code("int main(void)\n{\n    return 0;\n}")
r.page_break()
r.save("report.docx")
```

- 正文从封面后的新页开始。正文内容的第一块会通过显式分页符起页；之后的 `h1` 默认 `page_break=True`。
- `h1` 的第一个正文标题不会因为 `page_break` 再产生一张空白页。
- `table` / `figure` 的宽度不能超过当前节的版心宽度（页面宽度 - 左右页边距），否则抛 `ValueError`。
- 标题文本不解析行内标记；`p` / `plain` / `ref` / `bullets` / 表格单元格会解析。
- 表格自动设置列宽、边框、表头底纹、表头重复、禁止行内断页。

### 返回值与异常

- `save(path)` 返回 `Path`，会自动创建不存在的父目录。
- 找不到封面或图片会抛出 `FileNotFoundError`。
- 规范与参数校验失败会抛出 `ValueError`。
- 封面中没有对应的占位符时不会抛异常，相关占位符保持原样并记录到 `missing_placeholders`。

## `StyleProfile`

```python
from labreport import Report, StyleProfile

profile = StyleProfile(body_size=12, body_first_line_indent=24, h1_size=18)
r = Report("cover.docx", style=profile)
```

也可以传字典，效果相同：

```python
r = Report("cover.docx", style={"body_size": 12, "body_first_line_indent": 24})
```

完整字段见 [spec.md](spec.md#样式参数)。

## `build_from_spec`

```python
from labreport import build_from_spec

result = build_from_spec(
    "report.toml",
    output=None,                  # None → 规范里的 output / report.docx
    cover=None,                   # None → 规范里的 cover；规范也没有 cover 时默认不生成封面
    pdf=False,                    # True → 调用 LibreOffice 导出同名 PDF
    keep_cover_paragraphs=None,   # None → 规范里的 cover_paragraphs
)
print(result.docx)
print(result.pdf)
print(result.missing_placeholders)
```

`BuildResult` 字段：`docx: Path`、`pdf: Path | None`、`missing_placeholders: set[str]`。

路径规则：规范里的 `cover` / `output` / 图片路径相对规范文件；函数参数 `output` / `cover` 相对当前工作目录（CLI 也是同样的语义）。构建前先执行 `validate_spec_data()`。

## Schema 导出与预检

```python
from labreport import (
    SpecValidationError,
    check_spec_file,
    report_json_schema,
    validate_spec_data,
)

schema = report_json_schema()          # 标准 JSON Schema Draft 2020-12（新字典）
validate_spec_data({"sections": [{"type": "p", "text": "正文"}]})  # 只检查数据，不读写文件

summary = check_spec_file("report.toml")
print(summary.blocks, summary.tables, summary.figures, summary.missing_placeholders)
```

- `validate_spec_data(data) -> None`：纯 Python、零第三方依赖的数据校验；失败抛 `SpecValidationError`（`ValueError` 子类），完整错误在 `.errors`，字符串形式只显示前 8 条。
- `check_spec_file(spec_path, *, cover=None, keep_cover_paragraphs=None) -> CheckResult`：在内存中执行 Schema 和排版器检查（模板版心、表格总宽、图片路径与宽度等），**不写出 DOCX 或 PDF**。`CheckResult` 含 `blocks`、`tables`、`figures`、`missing_placeholders`。
- CLI 对应命令：`labreport schema [-o 文件]` 与 `labreport validate 规范文件 [--cover ...] [--cover-paragraphs N]`。

完整说明见 [schema.md](schema.md)。

## 封面辅助

```python
from labreport.cover import create_cover_docx, fill_placeholders
from docx import Document

create_cover_docx("templates/cover.docx")  # 生成通用封面模板
doc = Document("cover.docx")
missing = fill_placeholders(doc, {"student_name": "张三"})
```

- `create_cover_document(profile=None) -> Document`：构造通用封面文档。
- `create_cover_docx(path, profile=None) -> Path`：保存通用封面。
- `fill_placeholders(doc, mapping=None) -> set[str]`：按 run 替换 `{{key}}`，返回未填充的键。
- 内置封面占位符：`course_name`、`course_code`、`report_title`、`student_name`、`student_id`、`class_name`、`teacher_name`、`submit_date`、`school_name`。

## `labreport.pdf`

```python
from labreport.pdf import export_pdf, find_soffice

print(find_soffice())          # None 或 soffice 可执行文件路径
export_pdf("report.docx")      # 生成同名 report.pdf
```

- `export_pdf(docx_path, pdf_path=None, *, timeout=180) -> Path`
- 依赖本机 LibreOffice；`SOFFICE` 环境变量可指定可执行文件。转换在临时目录完成，成功后移动到目标位置。
- 导出失败时抛出 `RuntimeError`，错误消息包含 LibreOffice 的输出。

## `labreport.diagrams.Canvas`

见 [diagrams.md](diagrams.md)。
