"""CLI subcommands for the shared materials -> report.json pipeline."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from .capabilities import build_capabilities
from .draft import (
    check_sections,
    compose_workspace,
    draft_workspace,
    finalize_workspace,
    make_local_outline,
    plan_workspace,
    prepare_contexts,
    source_warnings,
    write_workspace,
)
from .ingest import ingest_workspace, ocr_backend_status
from .json_io import read_json
from .llm import CachedLLMClient, LLMConfig, make_transport_client
from .office_convert import doctor_report


def _print_workdir_warnings(workdir: str | Path, limit: int = 8) -> None:
    for warning in source_warnings(workdir)[:limit]:
        print(f"警告：{warning['message']}", file=sys.stderr)


def _print_unresolved_from_provenance(output_json: str | Path) -> None:
    """Surface missing real-data items prettily at the end of compose/draft."""
    output = Path(output_json)
    prov = output.with_name(output.stem + "_provenance.json")
    if not prov.is_file():
        return
    try:
        data = read_json(prov)
    except Exception:
        return
    items = [
        str(q)
        for unit in data.get("units", [])
        for q in (unit.get("unresolved_questions") or [])
    ]
    if not items:
        return
    print(f"\n待补充真实信息清单（正文未显示占位，共 {len(items)} 项；详见 {prov.name}）：", file=sys.stderr)
    for idx, item in enumerate(items, 1):
        print(f"  {idx}. {item}", file=sys.stderr)


def _default_workdir(input_path: str) -> Path:
    p = Path(input_path)
    stem = p.stem if p.is_file() else p.name
    stem = stem or "materials"
    return Path.cwd() / f"{stem}_labreport_work"


def _add_llm_args(p: Any) -> None:
    p.add_argument("--provider", choices=("openai", "ollama"), default=None, help="模型提供方（默认读 LABREPORT_PROVIDER 或 openai）")
    p.add_argument("--model", default=None, help="模型名（或环境变量 LABREPORT_MODEL）")
    p.add_argument("--base-url", default=None, help="API 根地址（OpenAI 兼容默认环境变量 LABREPORT_BASE_URL；Ollama 默认 127.0.0.1:11434）")
    p.add_argument("--api-key-env", default="LABREPORT_API_KEY", help="从哪个环境变量读取 API Key，避免在命令行暴露密钥")
    p.add_argument("--timeout", type=float, default=180.0, help="单次模型请求超时秒数")
    p.add_argument("--temperature", type=float, default=0.2, help="采样温度")
    p.add_argument("--max-tokens", type=int, default=8192, help="单次响应最大 token 数上限")
    p.add_argument(
        "--response-format",
        choices=("json_object", "json_schema", "prompt"),
        default=None,
        help="OpenAI 兼容模式默认 json_object；Ollama 默认 json_schema（原生 Schema 约束）",
    )
    p.add_argument("--no-cache", action="store_true", help="不使用磁盘 LLM 响应缓存（usage.jsonl 仍记录用量）")
    p.add_argument("--vision", action="store_true", help="把本节相关图片（figures）连同图片文件一起发给支持视觉的模型（会增加 token）")
    p.add_argument("--vision-max-images", type=int, default=4, help="--vision 时每节最多发送的图片数（默认 4）")


def _client_from_args(args: Any, workdir: Path) -> CachedLLMClient:
    provider = args.provider or os.environ.get("LABREPORT_PROVIDER") or "openai"
    model = args.model or os.environ.get("LABREPORT_MODEL") or ""
    response_format = args.response_format or ("json_schema" if provider == "ollama" else "json_object")
    cfg = LLMConfig(
        provider=provider,
        model=model,
        base_url=args.base_url or "",
        api_key_env=args.api_key_env,
        timeout=args.timeout,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        response_format=response_format,
    )
    transport = make_transport_client(cfg)
    return CachedLLMClient(transport, workdir, use_cache=not args.no_cache)


def _parse_style_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _kv_pairs(items: list[str] | None, typed: bool) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"参数必须是 key=value 形式：{item}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"空键名：{item}")
        result[key] = _parse_style_value(value.strip()) if typed else value.strip()
    return result


def register_draft_commands(sub: Any) -> None:
    doctor = sub.add_parser("doctor", help="检查本机可用的 Office 转换工具（Word/PowerPoint/WPS/LibreOffice）与运行环境")
    doctor.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    doctor.add_argument("--no-probe", action="store_true", help="只检查注册/安装情况，不实际实例化 Office COM")

    capabilities = sub.add_parser("capabilities", help="输出机器可读的环境、样式预设、命令与限制（0 LLM token；供 Agent 一次查询，不必读源码/探测环境）")
    capabilities.add_argument("--json", action="store_true", help="输出 JSON（默认也是 JSON，便于 Agent 直接消费）")

    finalize = sub.add_parser("finalize", help="一次完成 compose + validate/build + check-report（0 LLM token；页数/样式预算默认读 outline.layout/style）")
    finalize.add_argument("--workdir", required=True, help="工作目录")
    finalize.add_argument("-o", "--output", help="输出 report.json 路径（默认 <workdir>/report.json）")
    finalize.add_argument("--docx", help="输出 DOCX 路径（默认 <report.json 所在目录>/<outline.output>）")
    finalize.add_argument("--pdf", action="store_true", help="同时用 LibreOffice 导出 PDF")
    finalize.add_argument("--cover", help="封面模板路径（优先级高于 student.json 与 outline）")
    finalize.add_argument("--meta", action="append", default=None, help="覆盖 meta 字段，如 report_title=xxx，可重复")
    finalize.add_argument("--style", action="append", default=None, help="覆盖 style 字段，如 body_size=12，可重复")
    finalize.add_argument("--allow-incomplete-sources", action="store_true", help="仅在用户明确确认后，允许关键扫描页未识别时继续")
    finalize.add_argument("--min-body-pages", type=int, metavar="N", help="覆盖 outline.layout.min_body_pages")
    finalize.add_argument("--max-body-pages", type=int, metavar="N", help="覆盖 outline.layout.max_body_pages")
    finalize.add_argument("--cover-pages", type=int, metavar="N", help="覆盖 outline.layout.cover_pages（默认有封面为 1，无封面为 0）")
    finalize.add_argument("--numbering", choices=("global", "chapter"), help="覆盖 outline.layout.numbering")
    finalize.add_argument("--node", help="LibreOffice Kit 的 Node 可执行文件（默认自动发现）")
    finalize.add_argument("--kit-cli", help="LibreOffice Kit CLI 脚本路径（默认自动发现）")
    finalize.add_argument("--page-count", type=int, help="已知页数；提供时跳过 LibreOffice 渲染")
    finalize.add_argument("--skip-check", action="store_true", help="只合成/构建，不运行 check-report")
    finalize.add_argument("--json", action="store_true", help="以 JSON 输出合并结果")

    ingest = sub.add_parser("ingest", help="本地抽取 PDF/DOCX/PPTX/文本/图片并缓存（0 LLM token）")
    ingest.add_argument("input", help="材料文件夹或单个文件")
    ingest.add_argument("--workdir", help="工作缓存目录（默认在材料旁的当前目录下新建 <名称>_labreport_work）")
    ingest.add_argument("--no-ocr", action="store_true", help="不运行本地 OCR；扫描页将记录为未解析")
    ingest.add_argument("--ocr-lang", default="chi_sim+eng", help="Tesseract 语言参数（默认 chi_sim+eng；RapidOCR 使用自带中英文模型，忽略此参数）")
    ingest.add_argument("--ocr-backend", choices=("auto", "rapidocr", "tesseract"), default="auto", help="扫描页本地 OCR 后端（默认 auto：优先 RapidOCR，回退 Tesseract）")

    outline = sub.add_parser("outline", help="用本地模板/任务标题生成大纲与上下文包（0 LLM token）")
    outline.add_argument("--workdir", required=True, help="ingest 创建的工作目录")
    outline.add_argument("--force", action="store_true", help="覆盖已有 outline.json（默认保留人工修改）")

    plan = sub.add_parser("plan", help="调用模型规划或整理 outline.json（会保护已存在大纲）")
    plan.add_argument("--workdir", required=True, help="工作目录")
    plan.add_argument("--force", action="store_true", help="允许覆盖已有 outline.json（慎用：人工修改也会被覆盖）")
    plan.add_argument("--extra-instructions", default="", help="附加规划要求（如页数/风格/侧重点）")
    plan.add_argument("--max-retries", type=int, default=1, help="大纲校验失败后的额外重试次数（默认 1）")
    _add_llm_args(plan)

    context = sub.add_parser("context", help="按当前 outline 重建分节上下文包 contexts/*.json（0 LLM token）")
    context.add_argument("--workdir", required=True, help="工作目录")

    write = sub.add_parser("write", help="用模型补写缺失/未通过校验的小节（断点续跑）")
    write.add_argument("--workdir", required=True, help="工作目录")
    write.add_argument("--section", dest="section_ids", action="append", default=None, help="只写指定 section ID；可重复多次")
    write.add_argument("--force", action="store_true", help="即使已有有效小节文件也重新生成（若提示未变，磁盘 LLM 缓存仍可命中）")
    write.add_argument("--max-retries", type=int, default=1, help="每个小节内容/Schema 校验失败后的额外重试次数（默认 1）")
    write.add_argument("--allow-incomplete-sources", action="store_true", help="显式允许在部分任务/评分扫描页未识别时继续（不推荐）")
    write.add_argument("--context-chars", type=int, default=9000, help="每个小节携带的检索原文最大字符预算（默认 9000）")
    _add_llm_args(write)

    check = sub.add_parser("check-sections", help="纯本地检查已写入的小节 JSON，报告缺失与无效项（Skill 使用）")
    check.add_argument("--workdir", required=True, help="工作目录")
    check.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    compose = sub.add_parser("compose", help="把全部有效小节合成自包含 report.json（0 LLM token）")
    compose.add_argument("--workdir", required=True, help="工作目录")
    compose.add_argument("-o", "--output", help="输出 report.json 路径（默认 <workdir>/report.json）")
    compose.add_argument("--cover", help="封面模板路径（优先级高于 student.json 与 outline）")
    compose.add_argument("--meta", action="append", default=None, help="覆盖 meta 字段，如 report_title=xxx，可重复")
    compose.add_argument("--style", action="append", default=None, help="覆盖 style 字段，如 body_size=12，可重复")
    compose.add_argument("--allow-incomplete-sources", action="store_true", help="仅在用户明确确认后，允许关键扫描页未识别时合成")

    draft = sub.add_parser("draft", help="从材料目录一键生成 report.json（支持断点续跑、本地大纲或 AI 规划）")
    draft.add_argument("input", help="材料文件夹或单个文件")
    draft.add_argument("--workdir", help="工作目录（默认 <材料名>_labreport_work）")
    draft.add_argument("-o", "--output", help="输出 report.json 路径（默认 <workdir>/report.json）")
    draft.add_argument("--cover", help="封面模板路径")
    draft.add_argument("--local-outline", action="store_true", help="用本地标题生成大纲，节省大纲规划模型调用")
    draft.add_argument("--plan-only", action="store_true", help="只生成 outline.json 后停止；与 --local-outline 同用完全不需要模型")
    draft.add_argument("--force-outline", action="store_true", help="重新生成大纲（默认保留已有 outline.json）")
    draft.add_argument("--force-sections", action="store_true", help="重写全部小节（提示未变仍可命中磁盘 LLM 缓存）")
    draft.add_argument("--max-retries", type=int, default=1, help="小节校验失败额外重试次数（默认 1）")
    draft.add_argument("--extra-instructions", default="", help="AI 大纲规划的附加要求")
    draft.add_argument("--no-ocr", action="store_true", help="不运行本地 OCR")
    draft.add_argument("--ocr-backend", choices=("auto", "rapidocr", "tesseract"), default="auto", help="扫描页本地 OCR 后端（默认 auto：优先 RapidOCR，回退 Tesseract）")
    draft.add_argument("--allow-incomplete-sources", action="store_true", help="显式允许部分任务扫描页未识别时继续")
    _add_llm_args(draft)


def handle_draft_command(args: Any) -> int | None:
    cmd = args.command
    if cmd == "capabilities":
        data = build_capabilities()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    if cmd == "finalize":
        workdir = Path(args.workdir)
        result = finalize_workspace(
            workdir,
            output_json=args.output,
            docx_path=args.docx,
            pdf=args.pdf,
            cover=args.cover,
            meta_overrides=_kv_pairs(args.meta, typed=False),
            style_overrides=_kv_pairs(args.style, typed=True),
            allow_incomplete_sources=args.allow_incomplete_sources,
            min_body_pages=args.min_body_pages,
            max_body_pages=args.max_body_pages,
            cover_pages=args.cover_pages,
            numbering=args.numbering,
            node=args.node,
            kit_cli=args.kit_cli,
            page_count=args.page_count,
            skip_check=args.skip_check,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"已生成：{result['docx']}")
            if result.get("pdf"):
                print(f"已生成 PDF：{result['pdf']}")
            check = result.get("check_report")
            if check:
                status = "通过" if check.get("ok") else "未通过"
                print(f"check-report：{status}（总页数 {check.get('pages')}，正文 {check.get('body_pages')} 页）")
                for issue in check.get("issues", [])[:12]:
                    print(f"  [问题] {issue.get('code')}: {issue.get('message')}")
                for warning in check.get("warnings", [])[:8]:
                    print(f"  [提示] {warning.get('code')}: {warning.get('message')}")
            if result.get("unresolved_total"):
                print(f"待补充真实信息 {result['unresolved_total']} 项（详见 {result.get('provenance')}）")
        _print_workdir_warnings(workdir)
        return 0 if result["ok"] else 1

    if cmd == "doctor":
        report = doctor_report(probe=not args.no_probe)
        report["ocr"] = ocr_backend_status()
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"系统：{report['platform']}，Python {report['python']}")
            for target, items in report["converters"].items():
                print(f"\n→ 目标格式 .{target}")
                for item in items:
                    mark = "可用" if item["available"] else "不可用"
                    print(f"  [{mark}] {item['label']}：{item['detail']}")
            print("\n→ 扫描页本地 OCR 后端")
            for item in report["ocr"]:
                mark = "可用" if item["available"] else "不可用"
                print(f"  [{mark}] {item['label']}：{item['detail']}")
            print(f"\n手动转换允许格式：{'、'.join(report['manual_formats'])}")
            print("提示：旧版 .doc/.ppt 转换失败时不会中止流程，但会给出警告；损坏/加密/扫描文档可能只能提取空内容，继续生成可能得到空白或缺少依据的报告。")
        return 0

    if cmd == "ingest":
        workdir = Path(args.workdir) if args.workdir else _default_workdir(args.input)
        summary = ingest_workspace(
            args.input,
            workdir,
            enable_ocr=not args.no_ocr,
            ocr_lang=args.ocr_lang,
            ocr_backend=args.ocr_backend,
        )
        out = {"stage": "ingest", **summary, "next": f"labreport outline --workdir \"{summary['workdir']}\""}
        print(json.dumps(out, ensure_ascii=False, default=str, indent=2))
        _print_workdir_warnings(workdir)
        return 0

    if cmd == "outline":
        workdir = Path(args.workdir)
        data = make_local_outline(workdir, force=args.force)
        contexts = prepare_contexts(workdir)
        print(f"已生成/读取本地大纲：{workdir / 'outline.json'}（{len(data['sections'])} 个单元，已更新 {len(contexts)} 个上下文包；0 LLM token）")
        return 0

    if cmd == "plan":
        workdir = Path(args.workdir)
        client = _client_from_args(args, workdir)
        data = plan_workspace(
            workdir,
            client,
            force=args.force,
            extra_instructions=args.extra_instructions,
            max_retries=args.max_retries,
        )
        contexts = prepare_contexts(workdir)
        print(f"大纲就绪：{workdir / 'outline.json'}（{len(data['sections'])} 个单元，{len(contexts)} 个上下文包）。可直接编辑大纲，改动后运行 labreport context --workdir ...")
        return 0

    if cmd == "context":
        paths = prepare_contexts(args.workdir)
        print(f"已生成 {len(paths)} 个分节上下文包：{Path(args.workdir) / 'contexts'}（0 LLM token）")
        return 0

    if cmd == "write":
        workdir = Path(args.workdir)
        client = _client_from_args(args, workdir)
        stats = write_workspace(
            workdir,
            client,
            force=args.force,
            section_ids=args.section_ids,
            max_retries=args.max_retries,
            allow_incomplete_sources=args.allow_incomplete_sources,
            context_chars=args.context_chars,
            vision=args.vision,
            vision_max_images=args.vision_max_images,
        )
        print(json.dumps({"stage": "write", "workdir": str(workdir), **stats}, ensure_ascii=False, indent=2))
        _print_workdir_warnings(workdir)
        return 0

    if cmd == "check-sections":
        summary = check_sections(args.workdir)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(
                f"小节进度：{summary['valid']}/{summary['total']} 通过本地校验；"
                f"缺失 {len(summary['missing'])} 个，无效 {len(summary['invalid'])} 个"
            )
            for item in summary["invalid"][:10]:
                print(f"- {item['section_id']}: " + "；".join(item["errors"][:3]))
            for src in summary.get("source_issues", [])[:10]:
                print(f"- 来源未解析：{src}")
            for warning in summary.get("warnings", [])[:10]:
                print(f"- 警告：{warning['message']}")
            if summary.get("over_budget"):
                parts = [
                    f"{x['section_id']}（{x['char_count']} > {x['max_chars']}）"
                    for x in summary["over_budget"][:10]
                ]
                print("- 超出参考字符预算：" + "、".join(parts))
            if summary.get("stale") or summary.get("stale_manual"):
                print(
                    f"- 上下文已变化：{len(summary['stale'])} 个未手动修改的小节可在下次 write 时自动重生成；"
                    f"{len(summary['stale_manual'])} 个手动修改过的小节已保留（需重写请加 --force-sections）"
                )
        return 0 if summary["complete"] else 1

    if cmd == "compose":
        out = compose_workspace(
            args.workdir,
            output_json=args.output,
            cover=args.cover,
            meta_overrides=_kv_pairs(args.meta, typed=False),
            style_overrides=_kv_pairs(args.style, typed=True),
            allow_incomplete_sources=args.allow_incomplete_sources,
        )
        print(f"已合成 report.json（0 LLM token）：{out}\n下一步：python -m labreport validate \"{out}\" 或 python -m labreport build \"{out}\"")
        _print_workdir_warnings(args.workdir)
        _print_unresolved_from_provenance(out)
        return 0

    if cmd == "draft":
        workdir = Path(args.workdir) if args.workdir else _default_workdir(args.input)
        # Zero-model planning only mode: local outline + stop before writing prose.
        needs_llm = not (args.local_outline and args.plan_only)
        client = _client_from_args(args, workdir) if needs_llm else None
        summary = draft_workspace(
            args.input,
            workdir,
            client,
            output_json=args.output,
            local_outline=args.local_outline,
            plan_only=args.plan_only,
            force_outline=args.force_outline,
            force_sections=args.force_sections,
            max_retries=args.max_retries,
            allow_incomplete_sources=args.allow_incomplete_sources,
            enable_ocr=not args.no_ocr,
            extra_instructions=args.extra_instructions,
            vision=args.vision,
            vision_max_images=args.vision_max_images,
            ocr_backend=args.ocr_backend,
        )
        print(json.dumps({"stage": "draft", **summary}, ensure_ascii=False, default=str, indent=2))
        _print_workdir_warnings(workdir)
        if not args.plan_only and summary.get("report_json"):
            _print_unresolved_from_provenance(summary["report_json"])
        return 0

    return None
