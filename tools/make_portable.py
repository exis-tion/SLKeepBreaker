#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build dist/KeepBreaker-portable: the app plus a trimmed CPython runtime.

The portable folder needs no Python installation on the target PC.  It is
built from the Python that runs this script (``sys.base_prefix``), so run it
with the same 64-bit Python used for development::

    python tools/make_portable.py

Only the standard library is required to run the tool itself.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BUNDLE = DIST / "KeepBreaker-portable"
RUNTIME = BUNDLE / "runtime"
ZIP_PATH = DIST / "KeepBreaker-portable.zip"

APP_FILES = [
    "keep_fit_gen.py",
    "keep_fit_verify.py",
    "keep_fit_gui.py",
    "README.md",
    "使用说明.md",
    "run_gen.cmd",
    "run_verify.cmd",
    "启动GUI.cmd",
    "调试GUI.cmd",
]

APP_DIRS = ["samples", "docs"]

EXCLUDED_TOP = {"Doc", "include", "libs"}
EXCLUDED_LIB = {
    "site-packages",
    "idlelib",
    "turtledemo",
    "ensurepip",
    "venv",
    "pydoc_data",
    "test",
}
EXCLUDED_SUFFIX = {".pyc", ".pyo", ".pdb"}

USAGE_TEXT = r"""KeepBreaker 便携版 v1.0
========================

这是一个自带 Python 运行时的便携版本，目标电脑不需要安装 Python。

使用方法
--------
1. 把整个 KeepBreaker-portable 文件夹复制到任意位置（可放 U 盘）。
2. 双击“启动GUI.cmd”打开图形界面。
3. 第一次使用建议：数量改为 1，输出目录改为 pilot，点“开始生成”。
   把生成的 .fit 导入 Keep，确认日期/时长/里程/轨迹/分段都正常。
4. 试点正常后，把数量改回 30、输出目录改回 output，再批量生成。

文件夹说明
----------
启动GUI.cmd       打开图形界面（推荐）
调试GUI.cmd       带控制台的启动方式，用于排查错误
keep_fit_gui.py   GUI 源码
keep_fit_gen.py   生成器
keep_fit_verify.py 独立校验器
samples\          3 份合成测试夹具（用于自测，不含真实数据）
docs\             界面与 Keep 效果图
runtime\          内置 Python 3 运行时（请勿删除或移动）
output\           生成结果（首次生成时自动创建）
keepbreaker_settings.json  界面设置（自动保存）

注意
----
- 仅建议个人使用。生成记录可能违反 Keep 的服务条款，也可能被服务端识别；
  请勿用于社交分享、排行榜、保险理赔、健康证明等场景。
- 导入 Keep 前先只导入 1 条试点，检查无误后再导入其余记录。
- 如果 Keep 无法直接导入本地 FIT，可用佳速通（GarSync）的 FIT 导入/同步。
"""


def fail(message: str) -> int:
    print(f"ERROR: {message}")
    return 1


def ignore(directory: str, names: list[str], base: Path) -> list[str]:
    directory_path = Path(directory)
    try:
        relative = directory_path.resolve().relative_to(base.resolve())
    except ValueError:
        relative = None

    skipped: list[str] = []
    for name in names:
        suffix = Path(name).suffix.lower()
        if name == "__pycache__" or suffix in EXCLUDED_SUFFIX:
            skipped.append(name)
            continue
        if relative == Path(".") and name in EXCLUDED_TOP:
            skipped.append(name)
            continue
        if relative == Path("Lib") and (
            name in EXCLUDED_LIB or name.startswith("test")
        ):
            skipped.append(name)
            continue
    return skipped


def run(command: list[str], cwd: Path) -> None:
    print("+ " + " ".join(command))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    subprocess.run(command, cwd=cwd, check=True, env=env)


def write_usage() -> None:
    (BUNDLE / "使用说明.txt").write_text(USAGE_TEXT, encoding="utf-8-sig")


def build_zip() -> None:
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(BUNDLE.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            arcname = Path("KeepBreaker-portable") / path.relative_to(BUNDLE)
            archive.write(path, arcname.as_posix())


def folder_size_mb(path: Path) -> float:
    total = sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
    return total / (1024 * 1024)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the portable KeepBreaker bundle")
    parser.add_argument("--no-zip", action="store_true", help="do not create the zip")
    args = parser.parse_args(argv)

    try:
        import tkinter  # noqa: F401 - the bundle must be able to run the GUI
    except Exception as exc:
        return fail(f"this Python has no tkinter ({exc}); install tcl/tk first")

    base = Path(sys.base_prefix).resolve()
    python_exe = base / "python.exe"
    pythonw_exe = base / "pythonw.exe"
    if not python_exe.exists() or not pythonw_exe.exists():
        return fail(f"cannot find a full CPython runtime in {base}")

    print(f"source runtime : {base}")
    print(f"bundle         : {BUNDLE}")

    if BUNDLE.exists():
        shutil.rmtree(BUNDLE)
    BUNDLE.mkdir(parents=True)

    shutil.copytree(
        base,
        RUNTIME,
        ignore=lambda directory, names: ignore(directory, names, base),
    )
    for name in APP_FILES:
        shutil.copy2(ROOT / name, BUNDLE / name)
    for name in APP_DIRS:
        source = ROOT / name
        if source.is_dir():
            shutil.copytree(source, BUNDLE / name)
    write_usage()

    if not (RUNTIME / "python.exe").exists():
        return fail("runtime copy is missing python.exe")

    try:
        run(
            [
                str(RUNTIME / "python.exe"),
                "-c",
                "import sys, tkinter; print('runtime ok:', sys.version.split()[0],"
                " 'Tk', tkinter.TkVersion)",
            ],
            cwd=BUNDLE,
        )
        run([str(RUNTIME / "python.exe"), "keep_fit_gui.py", "--self-check"], cwd=BUNDLE)
    except subprocess.CalledProcessError as exc:
        return fail(f"portable runtime self-check failed (code {exc.returncode})")

    # Running the self-check may have created __pycache__ next to the app.
    for cache in BUNDLE.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)

    if not args.no_zip:
        build_zip()

    print("")
    print(f"bundle size    : {folder_size_mb(BUNDLE):.1f} MB")
    if ZIP_PATH.exists():
        print(f"zip size       : {ZIP_PATH.stat().st_size / (1024 * 1024):.1f} MB")
        print(f"zip            : {ZIP_PATH}")
    print("portable build PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
