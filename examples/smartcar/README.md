# 智能小车实验报告示例（已脱敏）

这是一个完整的课题报告案例，用来演示 LabReport 如何承载长正文、多层标题、表格、示意图、运行截图、代码块和参考文献。它由一份历史课程设计报告的内容迁移而来，正文使用数据块描述，封面和 DOCX 排版全部交给 LabReport。

> **使用说明**：本目录用于展示报告结构、内容组织和排版能力。文中的实验现象、测试记录、代码节选和截图均为示例素材，不代表使用者的真实实验过程或测量结果。请勿原样作为个人实验记录提交；二次使用时请替换为自己的真实数据、截图和分析，并遵守所在课程的学术规范。

## 目录内容

```text
examples/smartcar/
├── README.md             # 本说明
├── report.toml           # 174 个内容块：[meta] + sections
├── make_figures.py       # 用 labreport.diagrams.Canvas 重绘 6 张示意图
├── figures/              # 由 Canvas 生成的 6 张架构图 / 流程图 / 时序图
└── screenshots/          # 4 张静态示例素材图（含 1 张重绘脱敏图）
```

`report.toml` 包含：

- 4 章正文，以及参考文献和附录代码；
- 174 个内容块：6 个 `h1`、29 个 `h2`、8 个 `h3`、86 个 `p`、19 个 `table`、10 个 `figure`、6 个 `code`、10 个 `ref`；
- 默认正文字体、字号、行距、标题和表格样式与案例原稿一致，因此不需要额外 `[style]` 覆盖；
- 未指定 `cover`，构建时默认不生成封面、直接输出正文第一页；如需学校封面可显式指定 `cover` 路径，或使用 `labreport init` 生成的 `templates/cover.docx`。

## 生成报告

在仓库根目录安装 LabReport 后运行：

```powershell
# 仓库已附生成好的示意图；只有想修改图内文字或布局时才需要重新运行
python examples/smartcar/make_figures.py

# 生成 DOCX（不需要 LibreOffice）
python -m labreport build examples/smartcar/report.toml

# 可选：已安装 LibreOffice 时同时导出 PDF
python -m labreport build examples/smartcar/report.toml --pdf
```

默认输出：

- `examples/smartcar/report.docx`
- `examples/smartcar/report.pdf`（仅在使用 `--pdf` 且导出成功时生成）

这两个生成文件已被仓库 `.gitignore` 忽略。实际页数会随封面模板、字体和渲染器（Word / LibreOffice）变化，不固定承诺为某一页数。

## 脱敏处理清单

| 位置或项目 | 处理方式 |
|---|---|
| 原学校封面模板、校徽和“课程要求”附页 | **未复制**，改用代码即时生成的通用封面 |
| 原始成品 DOCX 与 PDF | **未复制**，避免携带原模板、图片或文档属性中的信息 |
| 姓名、学号、班级、教师、学校 | `report.toml` 的 `[meta]` 全部使用明确的虚构值，例如“示例学生”“示例教师”“示例大学”和示例学号 `2026000000`；`course_code` 为 `DEMO-EMB` |
| 构建报错截图 | 原图含本机用户目录（形如 `C:\Users\<用户名>\...`），**未复制原图**；重新绘制了顶部明确标注“脱敏重绘示例”的 `screenshots/02_build_error.png`，路径使用字面占位符 `<user>` 和 `<sdk>` |
| 其余 3 张素材图 | 逐张目视检查未见个人身份或凭据信息；重新编码为 PNG，去除原有文本/EXIF 类元数据 |
| 网络与串口环境值 | 原稿中的局域网 IP 泛化为示例地址 `192.168.1.100` 并写明“示例”；原稿中的具体 COM 端口号泛化为 `COMx` 或“实际 COM 口” |
| WiFi 凭据 | 代码块只保留宏名 `WIFI_SSID`、`WIFI_PASSWORD`，不含真实 SSID 或密码值 |

公开技术参考书目和开发板厂商/社区文档名称属于正常引用信息，予以保留。`screenshots/` 中的文件是静态素材；运行 `make_figures.py` 只会重画 `figures/` 中的 6 张示意图，不会覆盖素材截图。

## 改成自己的报告

1. 修改 `[meta]` 中的课程、题目和学籍信息。示例值可以直接替换。
2. 如需套用学校封面，准备一份只含封面或带占位符的 `cover.docx`，在 `report.toml` 顶层加入 `cover = "cover.docx"`。占位符必须位于同一个 run 中。
3. 替换 `screenshots/` 中为你自己实验产生的结果图，并核对正文中的图号、测试记录和分析结论一致。
4. 修改 `report.toml` 中对应 `[[sections]]` 块的 `text` 或表格数据，再运行 `labreport build`。不需要修改 `labreport/` 下的排版代码。

更多字段和样式参数见仓库的 [内容规范文档](../../docs/spec.md)。本示例同样受当前引擎限制：不生成原生 OMML 公式、代码语法高亮、自动目录或自动交叉引用。
