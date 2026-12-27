"""Command line interface for LabReport."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .check_report import check_report as run_check_report
from .check_report import format_check_text
from .cover import create_cover_docx
from .draft_cli import handle_draft_command, register_draft_commands
from .spec import build_from_spec, check_spec_file, report_json_schema

STARTER_TOML = r'''# LabReport 内容规范示例
# 写完以后执行：labreport build report.toml --pdf
cover = "cover.docx"
output = "report.docx"

[meta]
# 这些值会替换 cover.docx 中的 {{placeholder}}；也可以留空后手动填写。
report_title = ""
course_name = ""
course_code = ""
student_name = ""
student_id = ""
class_name = ""
teacher_name = ""
submit_date = "2026 年 12 月"
school_name = ""

# [style]  # 可选：覆盖默认字号/字体，完整字段见 docs/spec.md
# body_size = 10.5
# body_first_line_indent = 21.0

[[sections]]
type = "h1"
text = "1 概述"

[[sections]]
type = "p"
text = "这里写正文。支持 **加粗** 和 `行内代码`；段落会自动首行缩进。"

[[sections]]
type = "h2"
text = "1.1 表格示例"

[[sections]]
type = "table"
caption = "表 1-1  示例表格"
headers = ["项目", "说明"]
widths = [4.0, 10.0]
rows = [
  ["第一项", "示例内容"],
  ["第二项", "示例内容"],
]

[[sections]]
type = "h1"
text = "2 小结"

[[sections]]
type = "p"
text = "替换此内容，开始写你的报告。"

# 其他常用块：
#
# [[sections]]
# type = "figure"
# path = "figures/architecture.png"
# caption = "图 1-1  系统总体架构"
# width = 14.0
#
# [[sections]]
# type = "code"
# text = "int main(void) { return 0; }"
#
# [[sections]]
# type = "bullets"
# items = ["第一点", "第二点"]
'''


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="labreport",
        description="LabReport：使用 DOCX 封面模板和 TOML/JSON 内容规范，生成排版规范的中文报告。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  labreport init myreport\n"
            "  cd myreport\n"
            "  labreport build report.toml --pdf\n"
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"labreport {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    build = sub.add_parser("build", help="根据内容规范生成报告")
    build.add_argument("spec", help="内容规范文件（.toml / .json / .yaml）")
    build.add_argument("-o", "--output", help="输出 DOCX 路径（默认使用规范里的 output）")
    build.add_argument("--cover", help="指定封面模板路径（默认不生成封面；不指定且规范未写 cover 时直接输出正文）")
    build.add_argument("--pdf", action="store_true", help="生成后调用 LibreOffice 导出 PDF")
    build.add_argument(
        "--cover-paragraphs",
        type=int,
        dest="cover_paragraphs",
        metavar="N",
        help="只保留模板的前 N 个段落作为封面（模板后面有多余页面时使用）",
    )

    init = sub.add_parser("init", help="新建一个报告项目（cover.docx + report.toml）")
    init.add_argument("directory", nargs="?", default=".", help="项目目录（默认当前目录）")
    init.add_argument("--force", action="store_true", help="覆盖已存在的 report.toml / cover.docx")

    schema = sub.add_parser("schema", help="导出标准 JSON Schema（可用于模型结构化输出）")
    schema.add_argument("-o", "--output", help="写出到 JSON 文件；省略时直接打印到终端")

    validate = sub.add_parser("validate", help="在内存中完整预检规范，不写出 DOCX 或 PDF")
    validate.add_argument("spec", help="内容规范文件（.toml / .json / .yaml）")
    validate.add_argument("--cover", help="指定封面模板路径（默认不生成封面）")
    validate.add_argument(
        "--cover-paragraphs",
        type=int,
        dest="cover_paragraphs",
        metavar="N",
        help="只保留模板的前 N 个段落作为封面",
    )

    check = sub.add_parser(
        "check-report",
        help="检查已生成的 DOCX：页数、题注/引用、样式、页码、占位符",
    )
    check.add_argument("docx", help="待检查的 DOCX")
    check.add_argument(
        "--spec",
        help="生成该 DOCX 的内容规范（用于题注/标题/样式对照）",
    )
    check.add_argument("--min-body-pages", type=int, metavar="N")
    check.add_argument("--max-body-pages", type=int, metavar="N")
    check.add_argument("--cover-pages", type=int, default=1, metavar="N")
    check.add_argument(
        "--numbering",
        choices=("global", "chapter"),
        default="global",
        help="题注编号风格；默认连续编号",
    )
    check.add_argument(
        "--page-count",
        type=int,
        help="已知页数；提供时跳过 LibreOffice 渲染",
    )
    check.add_argument("--node", help="LibreOffice Kit 的 Node 可执行文件")
    check.add_argument("--kit-cli", help="LibreOffice Kit CLI 脚本路径")
    check.add_argument("--body-size", type=float)
    check.add_argument("--line-spacing", type=float)
    check.add_argument("--first-line-indent", type=float)
    check.add_argument("--h1-size", type=float)
    check.add_argument("--h2-size", type=float)
    check.add_argument("--h3-size", type=float)
    check.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 输出，便于 Agent 精确修复",
    )
    register_draft_commands(sub)
    return parser


def _print_missing(missing: set[str]) -> None:
    if missing:
        names = "、".join("{{" + name + "}}" for name in sorted(missing))
        print(f"提示：以下封面占位符尚未填写：{names}", file=sys.stderr)


def _cmd_build(args) -> int:
    result = build_from_spec(
        args.spec,
        output=args.output,
        cover=args.cover,
        pdf=args.pdf,
        keep_cover_paragraphs=args.cover_paragraphs,
    )
    print(f"已生成：{result.docx}")
    if result.pdf:
        print(f"已生成：{result.pdf}")
    _print_missing(result.missing_placeholders)
    return 0


def _cmd_schema(args) -> int:
    payload = json.dumps(report_json_schema(), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload, encoding="utf-8", newline="\n")
        print(f"已写出 JSON Schema：{target}")
    else:
        sys.stdout.write(payload)
    return 0


def _cmd_validate(args) -> int:
    result = check_spec_file(
        args.spec,
        cover=args.cover,
        keep_cover_paragraphs=args.cover_paragraphs,
    )
    print(
        f"校验通过：{result.blocks} 个内容块"
        f"（{result.tables} 个表格、{result.figures} 幅插图），未写出报告文件"
    )
    _print_missing(result.missing_placeholders)
    return 0


def _cmd_check_report(args) -> int:
    result = run_check_report(
        args.docx,
        spec_path=args.spec,
        min_body_pages=args.min_body_pages,
        max_body_pages=args.max_body_pages,
        cover_pages=args.cover_pages,
        numbering=args.numbering,
        page_count=args.page_count,
        node=args.node,
        kit_cli=args.kit_cli,
        body_size=args.body_size,
        line_spacing=args.line_spacing,
        first_line_indent=args.first_line_indent,
        h1_size=args.h1_size,
        h2_size=args.h2_size,
        h3_size=args.h3_size,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_check_text(result))
    return 0 if result["ok"] else 1


def _cmd_init(args) -> int:
    directory = Path(args.directory)
    if directory.exists() and not directory.is_dir():
        raise ValueError(f"目标不是目录：{directory}")
    directory.mkdir(parents=True, exist_ok=True)
    report_path = directory / "report.toml"
    cover_path = directory / "cover.docx"
    if not args.force and (report_path.exists() or cover_path.exists()):
        raise ValueError(
            f"{directory} 中已经存在 report.toml 或 cover.docx；"
            "如需覆盖请加 --force"
        )
    create_cover_docx(cover_path)
    report_path.write_text(STARTER_TOML, encoding="utf-8")
    print(f"已创建项目：{directory}")
    print(f"  {report_path.name}")
    print(f"  {cover_path.name}")
    print("下一步：")
    if str(directory) not in (".", ""):
        print(f'  cd "{directory}"')
    print("  # 编辑 report.toml 和 cover.docx 后：")
    print("  labreport build report.toml --pdf")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            return _cmd_build(args)
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "schema":
            return _cmd_schema(args)
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "check-report":
            return _cmd_check_report(args)
        handled = handle_draft_command(args)
        if handled is not None:
            return handled
    except (FileNotFoundError, ValueError, RuntimeError, ImportError, OSError, TypeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0
