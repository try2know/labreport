# `labreport check-report`

`validate` 检查内容规范（TOML/JSON）；`check-report` 检查**已经生成的 DOCX**。

```bash
python -m labreport check-report report.docx \
  --spec report.json \
  --min-body-pages 6 --max-body-pages 10 \
  --cover-pages 1 --numbering global \
  --json
```

检查项：

- 总页数 / 正文页数（需要 LibreOffice；或 `--page-count N`）
- 页脚 `PAGE` 域、`titlePg`（封面不显示页码）
- 正文与标题样式：字号、中文/西文字体、行距、首行缩进（以 `--spec` 的 `[style]` 为准，可用 `--body-size`、`--line-spacing`、`--first-line-indent`、`--h1-size` 等覆盖）
- 一/二/三级标题是否齐全
- 表格/图片数量
- 题注是否存在、正文是否引用、编号是否连续
- 正文占位符（`【待补充…】`、`【待填写】`、`请填写`、`TODO`）
- DOCX 元数据默认值（warning）

## 页数来源

默认自动发现 LibreOffice Kit（环境变量 `LABREPORT_NODE` / `LABREPORT_LIBREOFFICE_KIT_CLI` 优先，其次 DSH 默认路径），否则尝试本机 LibreOffice（`soffice`）导出 PDF 后用 PyMuPDF 计数（需要 `pip install -e ".[pdf]"`）。

```powershell
# 通常不需要手动传路径；capabilities --json 会给出自动发现结果
python -m labreport capabilities --json
python -m labreport check-report report.docx --spec report.json --json

# 需要显式指定时：
python -m labreport check-report report.docx --spec report.json `
  --node "D:\dsh\resources\runtime\primary-runtime\dependencies\node\bin\node.exe" `
  --kit-cli "D:\dsh\resources\app.asar.unpacked\dsh\node_modules\@deepseek-ai\libreoffice-kit\lib\cli.js" `
  --json
```

也可以直接传 `--page-count N`。

**不使用 Microsoft Word COM。** 如果页数不可得，命令仍会做格式/引用检查，并在结果中给出 `PAGE_COUNT_UNAVAILABLE`；请求了 `--min-body-pages`/`--max-body-pages` 时这是 issue，否则是 warning。

## 推荐：用 `finalize` 一次完成

`finalize` 顺序执行 `compose → validate → build → check-report`，页数上下限、封面页数、编号、样式默认读取 `outline.json` 的 `layout`/`style`：

```powershell
python -m labreport finalize --workdir WORK_DIR --docx OUT_DOCX --json
```

- 返回 `ok`、`report_json`、`docx`、`check_report`（`pages`/`body_pages`/`issues`/`warnings`）、`unresolved_total`。
- `ok=true` 且 `issues=[]` 时直接结束验收；不要再渲染 PDF 或逐页看图。
- 有 `issues` 时只修改被点名的 section 或 `outline.json` 的 `style`/`layout`，再运行一次；建议最多 2 次。
- 需要 PDF 且本机有 LibreOffice 时加 `--pdf`；需要忽略未解析来源时加 `--allow-incomplete-sources`。

## 返回码

`0`：没有 issues；`1`：存在 issues（`warnings` 不导致非零退出码）。`--json` 结构包含 `ok`、`pages`、`body_pages`、`page_count_source`、`issues`、`warnings`。
