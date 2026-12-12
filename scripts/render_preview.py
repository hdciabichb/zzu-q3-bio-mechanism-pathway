#!/usr/bin/env python3
"""Render an editable SVG to real PNG/PDF previews using available tools.

Only Python's standard library is required for discovery and validation.
CairoSVG is optional and is invoked in a timeout-controlled subprocess.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any


class RenderError(RuntimeError):
    """Raised when a requested preview cannot be produced and verified."""


def _run(command: list[str], timeout: float = 45) -> dict[str, Any]:
    """Run one renderer command and keep its diagnostics.

    ``encoding="utf-8", errors="replace"`` matters: a renderer that prints a
    localised (GBK/CP1252) error message used to kill the reader thread, leave
    ``stderr`` as ``None`` and crash the whole build with a ``TypeError`` that
    hid the real cause.
    """
    record: dict[str, Any] = {"command": command, "timeout_seconds": timeout}
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        record.update(
            {
                "returncode": completed.returncode,
                "stdout": (completed.stdout or "")[-2000:],
                "stderr": (completed.stderr or "")[-2000:],
            }
        )
    except subprocess.TimeoutExpired as exc:
        record.update(
            {
                "returncode": None,
                "error": f"TimeoutExpired: exceeded {timeout:.0f}s",
                "stdout": (exc.stdout or b"").decode("utf-8", "replace")[-2000:] if exc.stdout else "",
                "stderr": (exc.stderr or b"").decode("utf-8", "replace")[-2000:] if exc.stderr else "",
            }
        )
    except (OSError, UnicodeDecodeError) as exc:
        record.update({"returncode": None, "error": f"{type(exc).__name__}: {exc}"})
    return record


def png_dimensions(path: Path) -> tuple[int, int]:
    with path.open("rb") as handle:
        header = handle.read(24)
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise RenderError(f"Not a valid PNG with an IHDR header: {path}")
    width, height = struct.unpack(">II", header[16:24])
    if width <= 0 or height <= 0:
        raise RenderError(f"Invalid PNG dimensions: {width}x{height}")
    return width, height


def verify_pdf(path: Path) -> None:
    data = path.read_bytes()
    if len(data) < 100 or not data.startswith(b"%PDF-"):
        raise RenderError(f"Not a valid PDF: {path}")
    if b"%%EOF" not in data[-2048:]:
        raise RenderError(f"PDF has no nearby EOF marker: {path}")


def _cairosvg_available() -> bool:
    """Probe CairoSVG by rendering a 1x1 SVG, not by importing the module.

    ``import cairosvg`` succeeds on a machine whose native libcairo is missing;
    every real call then fails. Reporting that as "available" made the renderer
    report look better than the machine actually was.
    """
    if importlib.util.find_spec("cairosvg") is None:
        return False
    program = (
        "import cairosvg,io,sys;"
        "cairosvg.svg2png(bytestring=b'<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"1\" height=\"1\"/>',"
        "write_to=io.BytesIO());"
        "print('ok')"
    )
    record = _run([sys.executable, "-c", program], timeout=30)
    return record.get("returncode") == 0


def _resvg_py_available() -> bool:
    return importlib.util.find_spec("resvg_py") is not None


def _fitz_available() -> bool:
    return importlib.util.find_spec("fitz") is not None


def _attempt_resvg_py(svg: Path, target: Path, dpi: int, width: int, height: int,
                      timeout: float) -> dict[str, Any]:
    """resvg-py ships its own Rust renderer, so it needs no system libraries.

    It only rescales when it is told the target pixel size, so the dpi is turned
    into an explicit width/height instead of being passed through.
    """
    program = (
        "import sys,resvg_py;"
        "data=resvg_py.svg_to_bytes(svg_path=sys.argv[1],dpi=float(sys.argv[2]),"
        "width=int(sys.argv[3]),height=int(sys.argv[4]));"
        "open(sys.argv[5],'wb').write(bytes(data));"
        "print(getattr(resvg_py,'__version__','unknown'))"
    )
    command = [
        sys.executable, "-c", program, str(svg), str(dpi),
        str(max(1, round(width * dpi / 96))), str(max(1, round(height * dpi / 96))), str(target),
    ]
    record = _run(command, timeout)
    record.update({"renderer": "resvg-py", "format": "png", "executable": sys.executable})
    if record.get("returncode") == 0:
        record["version"] = (record.get("stdout") or "").strip()
    return record


def _attempt_fitz(svg: Path, target: Path, fmt: str, dpi: int, timeout: float) -> dict[str, Any]:
    """PyMuPDF/MuPDF fallback: raster for PNG, vector conversion for PDF."""
    if fmt == "png":
        program = (
            "import sys,fitz;"
            "doc=fitz.open(sys.argv[1]);"
            "page=doc[0];"
            "pix=page.get_pixmap(dpi=int(sys.argv[3]));"
            "pix.save(sys.argv[2]);"
            "print(fitz.__doc__.strip().splitlines()[0] if getattr(fitz,'__doc__',None) else 'pymupdf')"
        )
    else:
        program = (
            "import sys,fitz;"
            "src=fitz.open(sys.argv[1]);"
            "open(sys.argv[2],'wb').write(src.convert_to_pdf());"
            "print(getattr(fitz,'__version__','pymupdf'))"
        )
    command = [sys.executable, "-c", program, str(svg), str(target), fmt, str(dpi)]
    record = _run(command, timeout)
    record.update({"renderer": "pymupdf", "format": fmt, "executable": sys.executable})
    if record.get("returncode") == 0:
        record["version"] = (record.get("stdout") or "").strip()
    return record


def _attempt_cairo(svg: Path, target: Path, fmt: str, dpi: int, timeout: float) -> dict[str, Any]:
    program = (
        "import cairosvg,sys; "
        "fmt=sys.argv[3]; scale=float(sys.argv[4]); "
        "(cairosvg.svg2png(url=sys.argv[1],write_to=sys.argv[2],scale=scale) "
        "if fmt=='png' else cairosvg.svg2pdf(url=sys.argv[1],write_to=sys.argv[2])); "
        "print(getattr(cairosvg,'__version__','unknown'))"
    )
    command = [sys.executable, "-c", program, str(svg), str(target), fmt, str(dpi / 96.0)]
    record = _run(command, timeout)
    record.update({"renderer": "cairosvg", "format": fmt, "executable": sys.executable})
    if record.get("returncode") == 0:
        record["version"] = record.get("stdout", "").strip()
    return record


def _attempt_command(
    svg: Path,
    target: Path,
    fmt: str,
    dpi: int,
    renderer: str,
    executable: str,
    width: int,
    height: int,
    timeout: float,
) -> dict[str, Any]:
    if renderer == "rsvg-convert":
        if fmt == "png":
            command = [executable, "--format", "png", "--zoom", f"{dpi / 96.0:.6f}", "--output", str(target), str(svg)]
        else:
            command = [executable, "--format", "pdf", "--output", str(target), str(svg)]
    elif renderer == "inkscape":
        command = [executable, str(svg), f"--export-type={fmt}", f"--export-filename={target}"]
        if fmt == "png":
            command.append(f"--export-dpi={dpi}")
    elif renderer == "imagemagick":
        command = [executable, "-background", "white", "-density", str(dpi), str(svg), str(target)]
    elif renderer == "chromium":
        uri = svg.resolve().as_uri()
        if fmt == "png":
            command = [
                executable, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                f"--force-device-scale-factor={dpi / 96.0:.6f}", f"--window-size={width},{height}",
                f"--screenshot={target}", uri,
            ]
        else:
            command = [
                executable, "--headless", "--no-sandbox", "--disable-gpu",
                f"--print-to-pdf={target}", "--no-pdf-header-footer", uri,
            ]
    else:
        raise ValueError(f"Unsupported renderer: {renderer}")
    record = _run(command, timeout)
    record.update({"renderer": renderer, "format": fmt, "executable": executable})
    return record


BROWSER_NAMES = (
    "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
    "msedge", "microsoft-edge", "chrome",
)
WINDOWS_BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def _is_imagemagick(executable: str) -> bool:
    """Windows ships ``convert.exe`` (the filesystem tool), not ImageMagick.

    Calling that binary with ``-density`` returns "Invalid parameter" and, worse,
    a future flag set could touch the volume, so it is only accepted when its own
    version banner says ImageMagick.
    """
    record = _run([executable, "-version"], timeout=20)
    if record.get("returncode") != 0:
        return False
    banner = ((record.get("stdout") or "") + (record.get("stderr") or "")).lower()
    return "imagemagick" in banner


def _renderer_executables(renderer: str) -> list[str]:
    if renderer == "imagemagick":
        found = [path for name in ("magick", "convert") if (path := shutil.which(name))]
        return [path for path in found if _is_imagemagick(path)]
    if renderer == "chromium":
        found = [path for name in BROWSER_NAMES if (path := shutil.which(name))]
        found.extend(path for path in WINDOWS_BROWSERS if os.path.isfile(path))
        return found
    names = {
        "rsvg-convert": ["rsvg-convert"],
        "inkscape": ["inkscape"],
    }.get(renderer, [])
    return [path for name in names if (path := shutil.which(name))]


def _verify(target: Path, fmt: str, expected_dimensions: tuple[int, int] | None = None) -> dict[str, Any]:
    if not target.is_file() or target.stat().st_size < 100:
        raise RenderError(f"Renderer did not create a substantive {fmt.upper()} file: {target}")
    result: dict[str, Any] = {"path": str(target), "bytes": target.stat().st_size}
    if fmt == "png":
        width, height = png_dimensions(target)
        result.update({"width_px": width, "height_px": height})
        if expected_dimensions:
            expected_width, expected_height = expected_dimensions
            tolerance_width = max(2, round(expected_width * 0.005))
            tolerance_height = max(2, round(expected_height * 0.005))
            if abs(width - expected_width) > tolerance_width or abs(height - expected_height) > tolerance_height:
                raise RenderError(
                    f"PNG dimensions {width}x{height} do not match expected "
                    f"{expected_width}x{expected_height} within rasterization tolerance"
                )
            result["expected_width_px"] = expected_width
            result["expected_height_px"] = expected_height
    else:
        verify_pdf(target)
    return result


def render_svg(
    svg_path: str | Path,
    output_dir: str | Path | None = None,
    renderer: str = "auto",
    dpi: int = 300,
    png_name: str = "mechanism.png",
    pdf_name: str = "mechanism.pdf",
    width: int = 1600,
    height: int = 1000,
    deadline_seconds: float = 240,
) -> dict[str, Any]:
    """Render fresh PNG/PDF files and verify return codes, formats, and dimensions.

    Every attempt writes to a new temporary target. A verified file is atomically
    moved into place, so an old preview cannot satisfy a later failed rendering.
    """
    svg = Path(svg_path).resolve()
    if not svg.is_file():
        raise RenderError(f"SVG does not exist: {svg}")
    if dpi < 72 or dpi > 1200:
        raise RenderError("dpi must be between 72 and 1200")
    if deadline_seconds < 1 or deadline_seconds > 600:
        raise RenderError("deadline_seconds must be between 1 and 600")
    destination = Path(output_dir).resolve() if output_dir else svg.parent
    destination.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "requested_renderer": renderer,
        "requested_dpi": dpi,
        "deadline_seconds": deadline_seconds,
        "svg": str(svg),
        "svg_sha256": hashlib.sha256(svg.read_bytes()).hexdigest(),
        "attempts": [],
        "outputs": {},
        "errors": [],
        "status": "pending",
    }
    if renderer == "none":
        report["status"] = "skipped_by_explicit_request"
        return report

    available = {
        "resvg-py": _resvg_py_available(),
        "cairosvg": _cairosvg_available(),
        "rsvg-convert": _renderer_executables("rsvg-convert"),
        "inkscape": _renderer_executables("inkscape"),
        "chromium": _renderer_executables("chromium"),
        "pymupdf": _fitz_available(),
        "imagemagick": _renderer_executables("imagemagick"),
    }
    report["available"] = available
    if renderer != "auto":
        if renderer not in available:
            raise RenderError(f"Unknown renderer: {renderer}")
        if renderer in {"cairosvg", "resvg-py", "pymupdf"} and not available[renderer]:
            raise RenderError(f"{renderer} was requested but is not importable or cannot render")
        if renderer not in {"cairosvg", "resvg-py", "pymupdf"} and not available[renderer]:
            raise RenderError(f"{renderer} was requested but no usable executable was found")
        order = [renderer]
    else:
        # resvg-py first: it bundles its own renderer, so a machine without
        # libcairo or a browser still produces a real preview.
        order = ["resvg-py", "cairosvg", "rsvg-convert", "inkscape", "chromium", "pymupdf", "imagemagick"]

    deadline = time.monotonic() + deadline_seconds
    expected_dimensions = (max(1, round(width * dpi / 96)), max(1, round(height * dpi / 96)))
    for fmt, filename in (("png", png_name), ("pdf", pdf_name)):
        final_target = destination / filename
        if final_target.exists():
            final_target.unlink()
        succeeded = False
        with tempfile.TemporaryDirectory(prefix=f".{fmt}-render-", dir=destination) as temporary:
            trial_target = Path(temporary) / filename
            for name in order:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    report["errors"].append(f"Rendering deadline reached before {fmt} completion")
                    break
                if trial_target.exists():
                    trial_target.unlink()
                timeout = max(0.1, min(45.0, remaining))
                if name == "resvg-py":
                    if not available[name] or fmt != "png":
                        continue
                    record = _attempt_resvg_py(svg, trial_target, dpi, width, height, timeout)
                elif name == "pymupdf":
                    if not available[name]:
                        continue
                    record = _attempt_fitz(svg, trial_target, fmt, dpi, timeout)
                elif name == "cairosvg":
                    if not available[name]:
                        continue
                    record = _attempt_cairo(svg, trial_target, fmt, dpi, timeout)
                else:
                    executables = available[name]
                    if not executables:
                        continue
                    record = _attempt_command(svg, trial_target, fmt, dpi, name, executables[0], width, height, timeout)
                report["attempts"].append(record)
                if record.get("returncode") != 0:
                    report["errors"].append(
                        f"{name} {fmt} failed with returncode {record.get('returncode')}: "
                        f"{record.get('error') or record.get('stderr', '')[-500:]}"
                    )
                    continue
                try:
                    verified = _verify(trial_target, fmt, expected_dimensions if fmt == "png" else None)
                    os.replace(trial_target, final_target)
                    verified["path"] = str(final_target)
                    verified["renderer"] = name
                    verified["sha256"] = hashlib.sha256(final_target.read_bytes()).hexdigest()
                    report["outputs"][fmt] = verified
                    succeeded = True
                    break
                except (RenderError, OSError) as exc:
                    report["errors"].append(f"{name} {fmt}: {exc}")
                    if trial_target.exists():
                        trial_target.unlink()
        if not succeeded:
            report["errors"].append(f"No renderer produced a fresh verified {fmt.upper()} preview")

    if len(report["outputs"]) == 2:
        report["status"] = "rendered_and_verified"
    elif report["outputs"]:
        report["status"] = "partial"
    else:
        report["status"] = "failed"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("svg", help="Input SVG")
    parser.add_argument("--output-dir", help="Directory for PNG/PDF; defaults to SVG directory")
    parser.add_argument("--renderer", default="auto", choices=["auto", "resvg-py", "cairosvg", "rsvg-convert", "inkscape", "pymupdf", "imagemagick", "chromium", "none"])
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--width", type=int, default=1600, help="SVG width, used by Chromium fallback")
    parser.add_argument("--height", type=int, default=1000, help="SVG height, used by Chromium fallback")
    parser.add_argument("--png-name", default="mechanism.png")
    parser.add_argument("--pdf-name", default="mechanism.pdf")
    parser.add_argument("--deadline-seconds", type=float, default=240)
    parser.add_argument("--report", help="Optional JSON report path")
    args = parser.parse_args()
    try:
        report = render_svg(
            args.svg, args.output_dir, args.renderer, args.dpi, args.png_name, args.pdf_name,
            args.width, args.height, args.deadline_seconds,
        )
    except RenderError as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["status"] in {"rendered_and_verified", "skipped_by_explicit_request"} else 3


if __name__ == "__main__":
    raise SystemExit(main())
