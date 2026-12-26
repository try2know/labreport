"""Convert legacy Office files (.doc/.ppt) with Office software installed on this machine.

Backend priority: Microsoft Word/PowerPoint COM -> WPS Office COM (experimental)
-> LibreOffice (``soffice``). Conversion results are cached under the workdir.
When no backend is usable, callers get explicit manual-conversion guidance and a
warning that damaged/encrypted/scanned files may yield empty content.
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .pdf import find_soffice

CONVERTER_VERSION = 1
MANUAL_FORMATS = (".docx", ".pptx", ".pdf")

_GUIDANCE_TAIL = (
    "可选处理：1) 自行用 Word/PowerPoint/WPS 等工具把文件另存为允许格式"
    "（.docx / .pptx，或文字型 .pdf）后放回材料目录并重新运行；"
    "2) 或安装受支持的 Microsoft Office（Word/PowerPoint 2007 及以上）或 LibreOffice 后重试。"
    "注意：若文档已损坏、加密、为扫描件或转换异常，可能只能提取到空内容；"
    "继续生成可能得到空白或缺少依据的报告，建议转换后检查 brief.json 与 check-sections 输出。"
)

_WORD_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$src = $env:LR_SRC
$dst = $env:LR_DST
$progid = $env:LR_PROGID
$procName = $env:LR_PROC
$before = @()
$owned = @()
if ($procName) {
  try { $before = @(Get-CimInstance Win32_Process -Filter "Name='$procName.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match '/AUTOMATION' } | ForEach-Object { $_.ProcessId }) } catch { $before = @() }
}
$app = New-Object -ComObject $progid
if ($procName) {
  try { $owned = @(Get-CimInstance Win32_Process -Filter "Name='$procName.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match '/AUTOMATION' -and $before -notcontains $_.ProcessId } | ForEach-Object { $_.ProcessId }) } catch { $owned = @() }
}
try {
  try { $app.Visible = $false } catch {}
  try { $app.DisplayAlerts = 0 } catch {}
  try { $app.AutomationSecurity = 3 } catch {}
  $doc = $app.Documents.Open($src, $false, $true)
  try {
    $doc.SaveAs2($dst, 16)
  } finally {
    try { $doc.Close($false) } catch {}
  }
} finally {
  try { $app.Quit() } catch {}
  try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($app) | Out-Null } catch {}
  try { [GC]::Collect(); [GC]::WaitForPendingFinalizers() } catch {}
  Start-Sleep -Milliseconds 300
  foreach ($procId in $owned) {
    try {
      $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
      if ($p -and $p.CommandLine -match '/AUTOMATION') { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue }
    } catch {}
  }
}
"""

_POWERPOINT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$src = $env:LR_SRC
$dst = $env:LR_DST
$progid = $env:LR_PROGID
$procName = $env:LR_PROC
$before = @()
$owned = @()
if ($procName) {
  try { $before = @(Get-CimInstance Win32_Process -Filter "Name='$procName.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match '/AUTOMATION' } | ForEach-Object { $_.ProcessId }) } catch { $before = @() }
}
$app = New-Object -ComObject $progid
if ($procName) {
  try { $owned = @(Get-CimInstance Win32_Process -Filter "Name='$procName.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match '/AUTOMATION' -and $before -notcontains $_.ProcessId } | ForEach-Object { $_.ProcessId }) } catch { $owned = @() }
}
try {
  try { $app.Visible = -1 } catch {}
  try { $app.DisplayAlerts = 1 } catch {}
  $pres = $app.Presentations.Open($src, -1, 0, -1)
  try {
    $pres.SaveAs($dst, 24)
  } finally {
    try { $pres.Close() } catch {}
  }
} finally {
  try { $app.Quit() } catch {}
  try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($app) | Out-Null } catch {}
  try { [GC]::Collect(); [GC]::WaitForPendingFinalizers() } catch {}
  Start-Sleep -Milliseconds 300
  foreach ($procId in $owned) {
    try {
      $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
      if ($p -and $p.CommandLine -match '/AUTOMATION') { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue }
    } catch {}
  }
}
"""

_PROBE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$progid = $env:LR_PROGID
$app = New-Object -ComObject $progid
try {
  Write-Output ("OK:" + $app.Version)
} finally {
  try { $app.Quit() } catch {}
}
"""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _magic(path: Path) -> str:
    try:
        with path.open("rb") as f:
            head = f.read(8)
    except OSError:
        return "unknown"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    return "unknown"


def detect_office_format(path: str | Path) -> str:
    """Detect real document format from content, not only the extension."""
    path = Path(path)
    magic = _magic(path)
    if magic == "zip":
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
            if "word/document.xml" in names:
                return "docx"
            if "ppt/presentation.xml" in names:
                return "pptx"
        except Exception:
            pass
        return "zip"
    if magic == "ole":
        try:
            data = path.read_bytes()[:2_000_000]
        except OSError:
            data = b""
        if "WordDocument".encode("utf-16le") in data:
            return "doc"
        if "PowerPoint Document".encode("utf-16le") in data:
            return "ppt"
        if "Workbook".encode("utf-16le") in data or "Book".encode("utf-16le") in data:
            return "xls"
        ext = path.suffix.lower()
        if ext == ".doc":
            return "doc"
        if ext == ".ppt":
            return "ppt"
        return "ole"
    if magic == "rtf":
        ext = path.suffix.lower()
        return "doc" if ext in (".doc", ".docx") else "rtf"
    if magic == "pdf":
        return "pdf"
    return path.suffix.lower().lstrip(".") or "unknown"


def _powershell_exe() -> str | None:
    if os.name != "nt":
        return None
    return shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")


def _run_powershell(script: str, env_extra: dict[str, str], timeout: float, *, hide_window: bool = True) -> subprocess.CompletedProcess[str]:
    exe = _powershell_exe()
    if not exe:
        raise RuntimeError("当前系统没有可用的 PowerShell，无法调用 Office COM")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    env = dict(os.environ)
    env.update(env_extra)
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "env": env,
    }
    if os.name == "nt" and hide_window:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        **kwargs,
    )


def _com_registered(progid: str) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"{progid}\\CLSID"):
            return True
    except OSError:
        return False


def _probe_com(progid: str, timeout: float = 30.0) -> tuple[bool, str]:
    if not _com_registered(progid):
        return False, "COM 未注册"
    try:
        proc = _run_powershell(_PROBE_SCRIPT, {"LR_PROGID": progid}, timeout)
    except Exception as exc:
        return False, f"探测失败：{exc}"
    out = (proc.stdout or "").strip()
    if proc.returncode == 0 and out.startswith("OK:"):
        return True, f"COM 可用（版本 {out[3:].strip() or '未知'}）"
    detail = (proc.stderr or proc.stdout or "").strip().replace("\n", " ")[:200]
    return False, f"COM 实例化失败：{detail or '未知错误'}"


def _backends_for(target_ext: str) -> list[dict[str, Any]]:
    target = target_ext.lstrip(".").lower()
    if target == "docx":
        return [
            {"id": "msword", "label": "Microsoft Word", "engine": "word", "progid": "Word.Application"},
            {"id": "wps-writer", "label": "WPS 文字（实验性）", "engine": "word", "progid": "KWPS.Application"},
            {"id": "libreoffice", "label": "LibreOffice", "engine": "soffice", "progid": ""},
        ]
    if target == "pptx":
        return [
            {"id": "mspowerpoint", "label": "Microsoft PowerPoint", "engine": "powerpoint", "progid": "PowerPoint.Application"},
            {"id": "wps-presentation", "label": "WPS 演示（实验性）", "engine": "powerpoint", "progid": "KWPP.Application"},
            {"id": "libreoffice", "label": "LibreOffice", "engine": "soffice", "progid": ""},
        ]
    raise ValueError(f"不支持的目标格式：{target_ext}")


def office_backends(target_ext: str, probe: bool = False) -> list[dict[str, Any]]:
    """Report conversion backends and availability for docx/pptx targets."""
    result: list[dict[str, Any]] = []
    for backend in _backends_for(target_ext):
        item = dict(backend)
        if backend["engine"] == "soffice":
            exe = find_soffice()
            item["available"] = bool(exe)
            item["detail"] = exe or "未检测到 soffice（可安装 LibreOffice 或设置 SOFFICE 环境变量）"
        else:
            registered = _com_registered(backend["progid"])
            if probe and registered:
                ok, detail = _probe_com(backend["progid"])
                item["available"] = ok
                item["detail"] = detail
            else:
                item["available"] = registered
                item["detail"] = "COM 已注册（实际转换时验证）" if registered else "未检测到"
        result.append(item)
    return result


def doctor_report(probe: bool = True) -> dict[str, Any]:
    return {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "converters": {
            "docx": office_backends("docx", probe=probe),
            "pptx": office_backends("pptx", probe=probe),
        },
        "manual_formats": list(MANUAL_FORMATS),
        "note": "WPS 的 COM 兼容性未经本机验证，仅作为实验性后端；转换失败会自动继续尝试后续后端。",
    }


def _run_com_backend(backend: dict[str, Any], src: Path, dst: Path, timeout: float) -> None:
    script = _WORD_SCRIPT if backend["engine"] == "word" else _POWERPOINT_SCRIPT
    proc_name = "WINWORD" if backend["engine"] == "word" else "POWERPNT"
    if backend["id"].startswith("wps"):
        proc_name = "wps" if backend["engine"] == "word" else "wpp"
    proc = _run_powershell(
        script,
        {"LR_SRC": str(src), "LR_DST": str(dst), "LR_PROGID": backend["progid"], "LR_PROC": proc_name},
        timeout,
        hide_window=backend["engine"] == "word",
    )
    if proc.returncode != 0 or not dst.is_file() or dst.stat().st_size == 0:
        detail = (proc.stderr or proc.stdout or "").strip().replace("\n", " ")[:240]
        raise RuntimeError(detail or "Office COM 转换未生成有效文件")


def _run_soffice_backend(src: Path, target_ext: str, out_dir: Path, timeout: float) -> Path:
    soffice = find_soffice()
    if not soffice:
        raise RuntimeError("未检测到 soffice")
    proc = subprocess.run(
        [soffice, "--headless", "--norestore", "--convert-to", target_ext, "--outdir", str(out_dir), str(src)],
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    produced = out_dir / f"{src.stem}.{target_ext}"
    if proc.returncode != 0 or not produced.is_file() or produced.stat().st_size == 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace")[:240]
        raise RuntimeError(detail or "LibreOffice 转换未生成有效文件")
    return produced


def _failure_message(path: Path, target_ext: str, errors: list[str]) -> str:
    if not errors:
        reason = "未检测到可用的 Office 转换工具（Microsoft Word/PowerPoint、WPS 或 LibreOffice）"
    else:
        reason = "；".join(errors[:3])
    return (
        f"无法把 {path.name} 转换为 .{target_ext}：{reason}。"
        + _GUIDANCE_TAIL
    )


def convert_legacy(path: str | Path, target_ext: str, workdir: str | Path, *, timeout: float = 120.0) -> dict[str, Any]:
    """Convert a legacy Office file to docx/pptx, trying installed Office backends in order.

    Returns a dict with ``ok``, ``path`` (cached converted file), ``backend``,
    ``cached``, ``errors`` and ``message``. Never modifies the source file.
    """
    path = Path(path)
    workdir = Path(workdir)
    target = target_ext.lstrip(".").lower()
    cache_dir = workdir / "cache" / "converted"
    cache_dir.mkdir(parents=True, exist_ok=True)
    sha = _sha256_file(path)
    errors: list[str] = []
    suffix = f"_v{CONVERTER_VERSION}.{target}"
    for cached in sorted(cache_dir.glob(f"{sha[:24]}_*{suffix}")):
        if cached.is_file() and cached.stat().st_size > 0:
            backend_id = cached.name[len(sha[:24]) + 1 : -len(suffix)]
            label = next((b["label"] for b in _backends_for(target) if b["id"] == backend_id), backend_id)
            return {
                "ok": True,
                "path": cached,
                "backend": backend_id,
                "backend_label": label,
                "cached": True,
                "target_ext": target,
                "errors": errors,
                "message": f"已由 {label} 本地转换为 .{target}（使用缓存）",
            }
    for backend in _backends_for(target):
        if backend["engine"] == "soffice":
            if not find_soffice():
                continue
        elif not _com_registered(backend["progid"]):
            continue
        cached = cache_dir / f"{sha[:24]}_{backend['id']}{suffix}"
        if cached.is_file() and cached.stat().st_size > 0:
            return {
                "ok": True,
                "path": cached,
                "backend": backend["id"],
                "backend_label": backend["label"],
                "cached": True,
                "target_ext": target,
                "errors": errors,
                "message": f"已由 {backend['label']} 本地转换为 .{target}（使用缓存）",
            }
        tmp_dir = Path(tempfile.mkdtemp(prefix=f"lr_conv_{backend['id']}_", dir=str(cache_dir)))
        produced = tmp_dir / f"{path.stem}.{target}"
        try:
            if backend["engine"] == "soffice":
                produced = _run_soffice_backend(path, target, tmp_dir, timeout)
            else:
                _run_com_backend(backend, path, produced, timeout)
            if not produced.is_file() or produced.stat().st_size == 0:
                raise RuntimeError("转换结果为空文件")
            os.replace(produced, cached)
            return {
                "ok": True,
                "path": cached,
                "backend": backend["id"],
                "backend_label": backend["label"],
                "cached": False,
                "target_ext": target,
                "errors": errors,
                "message": f"已由 {backend['label']} 本地转换为 .{target} 后解析",
            }
        except subprocess.TimeoutExpired:
            errors.append(f"{backend['label']}：转换超时（{timeout:.0f}s）")
        except Exception as exc:
            errors.append(f"{backend['label']}：{str(exc)[:160]}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    return {
        "ok": False,
        "path": None,
        "backend": None,
        "backend_label": None,
        "cached": False,
        "target_ext": target,
        "errors": errors,
        "message": _failure_message(path, target, errors),
    }
