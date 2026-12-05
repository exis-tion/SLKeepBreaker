#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KeepBreaker GUI: generate and verify Keep-compatible FIT running records.

The window wraps :mod:`keep_fit_gen` and :mod:`keep_fit_verify`; it has no
third-party dependencies (tkinter only).  Settings, output and the packaged
Python runtime all live next to this file, so the whole folder can be copied
to another Windows PC.

Usage::

    python keep_fit_gui.py
    python keep_fit_gui.py --self-check
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import traceback
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter.scrolledtext import ScrolledText
except Exception as exc:  # pragma: no cover - only on a broken Python build
    print(f"this Python has no usable tkinter: {exc}", file=sys.stderr)
    print("install Python with tcl/tk, or use the portable bundle", file=sys.stderr)
    raise SystemExit(1)

import keep_fit_gen as gen
import keep_fit_verify as ver

APP_NAME = "KeepBreaker"
APP_TITLE = "KeepBreaker 跑步记录生成器"
APP_VERSION = "1.0"
SETTINGS_NAME = "keepbreaker_settings.json"
ERROR_LOG_NAME = "keepbreaker_error.log"

FONT_UI = ("Microsoft YaHei UI", 9)
FONT_LOG = ("Consolas", 9)

LOG_COLORS = {
    "info": "#1a1a1a",
    "muted": "#666666",
    "success": "#0a7a0a",
    "warn": "#a25a00",
    "error": "#b00020",
}


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@dataclass
class Settings:
    out_dir: str = ""
    count: int = gen.DEFAULT_COUNT
    seed: int = gen.DEFAULT_SEED
    days: int = gen.DEFAULT_DAYS
    end_date: str = ""
    exclude_dates: str = ""
    min_duration: int = gen.MIN_DURATION_S
    max_duration: int = gen.MAX_DURATION_S
    min_distance_m: int = gen.MIN_DISTANCE_CM // 100
    max_distance_m: int = gen.MAX_DISTANCE_CM // 100
    make_zip: bool = True
    with_stop_event: bool = False
    with_file_creator: bool = False
    manufacturer: int = 255
    product: int = 65535
    auto_verify: bool = True
    compare_samples: bool = True
    overwrite: bool = False


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_str(value: Any, default: str) -> str:
    return value if isinstance(value, str) else default


class SettingsStore:
    """Load/save the GUI state; falls back to %APPDATA% on read-only media."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else self._default_path()

    @staticmethod
    def _default_path() -> Path:
        candidate = app_dir() / SETTINGS_NAME
        try:
            app_dir().mkdir(parents=True, exist_ok=True)
            if os.access(app_dir(), os.W_OK):
                return candidate
        except OSError:
            pass
        appdata = os.environ.get("APPDATA") or str(Path.home())
        return Path(appdata) / APP_NAME / SETTINGS_NAME

    def load(self) -> Settings:
        data: dict[str, Any] = {}
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        except Exception:
            data = {}

        defaults = Settings()
        defaults.out_dir = str(app_dir() / "output")
        settings = Settings()
        for field in fields(Settings):
            default = getattr(defaults, field.name)
            value = data.get(field.name, default)
            if isinstance(default, bool):
                setattr(settings, field.name, _as_bool(value, default))
            elif isinstance(default, int):
                setattr(settings, field.name, _as_int(value, default))
            else:
                setattr(settings, field.name, _as_str(value, default))
        if not settings.out_dir.strip():
            settings.out_dir = defaults.out_dir
        return settings

    def save(self, settings: Settings) -> None:
        payload = json.dumps(asdict(settings), ensure_ascii=False, indent=2)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(payload, encoding="utf-8")
        except OSError:
            appdata = os.environ.get("APPDATA") or str(Path.home())
            fallback = Path(appdata) / APP_NAME / SETTINGS_NAME
            try:
                fallback.parent.mkdir(parents=True, exist_ok=True)
                fallback.write_text(payload, encoding="utf-8")
                self.path = fallback
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Small widgets
# ---------------------------------------------------------------------------


class ScrollableFrame(ttk.Frame):
    """A vertically scrollable container for the settings panel."""

    def __init__(self, master: tk.Misc, width: int = 390) -> None:
        super().__init__(master)
        self.canvas = tk.Canvas(
            self, borderwidth=0, highlightthickness=0, width=width
        )
        self.scrollbar = ttk.Scrollbar(
            self, orient="vertical", command=self.canvas.yview
        )
        self.inner = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window(
            (0, 0), window=self.inner, anchor="nw"
        )
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def _on_inner(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._window, width=max(200, event.width))

    def _bind_wheel(self, _event: tk.Event) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

    def _unbind_wheel(self, _event: tk.Event) -> None:
        self.canvas.unbind_all("<MouseWheel>")

    def _on_wheel(self, event: tk.Event) -> None:
        delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta, "units")


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------


class KeepBreakerApp:
    def __init__(self, root: tk.Tk, store: SettingsStore) -> None:
        self.root = root
        self.store = store
        self.settings = store.load()
        self.events: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.running = False
        self.task: str | None = None
        self.last_result: gen.GenerationResult | None = None
        self.last_report: ver.VerifyReport | None = None

        self._create_vars()
        self._configure_root()
        self._build_style()
        self._build_ui()
        self._apply_settings()
        self._bind_events()
        self._log_welcome()
        self.root.after(120, self._poll)

    # -- setup ---------------------------------------------------------
    def _create_vars(self) -> None:
        self.var_out = tk.StringVar()
        self.var_count = tk.StringVar()
        self.var_seed = tk.StringVar()
        self.var_days = tk.StringVar()
        self.var_end = tk.StringVar()
        self.var_exclude = tk.StringVar()
        self.var_min_duration = tk.StringVar()
        self.var_max_duration = tk.StringVar()
        self.var_min_distance = tk.StringVar()
        self.var_max_distance = tk.StringVar()
        self.var_make_zip = tk.BooleanVar(value=True)
        self.var_auto_verify = tk.BooleanVar(value=True)
        self.var_overwrite = tk.BooleanVar(value=False)
        self.var_compare_samples = tk.BooleanVar(value=True)
        self.var_stop_event = tk.BooleanVar(value=False)
        self.var_file_creator = tk.BooleanVar(value=False)
        self.var_manufacturer = tk.StringVar()
        self.var_product = tk.StringVar()
        self.var_status = tk.StringVar(value="就绪")

    def _configure_root(self) -> None:
        self.root.title(f"{APP_TITLE} v{APP_VERSION}")
        self.root.geometry("1040x740")
        self.root.minsize(900, 620)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        for theme in ("vista", "winnative", "clam"):
            if theme in style.theme_names():
                try:
                    style.theme_use(theme)
                    break
                except tk.TclError:
                    continue
        style.configure(".", font=FONT_UI)
        style.configure("Hint.TLabel", foreground="#666666")
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 14, "bold"))
        style.configure("Generate.TButton", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Pass.TLabel", foreground="#0a7a0a",
                        font=("Microsoft YaHei UI", 12, "bold"))
        style.configure("Fail.TLabel", foreground="#b00020",
                        font=("Microsoft YaHei UI", 12, "bold"))
        style.configure("Treeview", rowheight=22)

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=10)
        main.grid(row=0, column=0, sticky="nsew")
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)

        self.left = ScrollableFrame(main, width=400)
        self.left.grid(row=0, column=0, sticky="ns", padx=(0, 10))

        self.notebook = ttk.Notebook(main)
        self.notebook.grid(row=0, column=1, sticky="nsew")

        self._build_log_tab()
        self._build_verify_tab()
        self._build_route_tab()
        self._build_settings()
        self._build_bottom(main)

    def _build_settings(self) -> None:
        parent = self.left.inner

        # Output ------------------------------------------------------
        box = ttk.LabelFrame(parent, text="输出")
        box.pack(fill="x", pady=(0, 8))
        row = ttk.Frame(box)
        row.pack(fill="x", padx=8, pady=(6, 2))
        ttk.Label(row, text="目录").pack(side="left")
        ttk.Entry(row, textvariable=self.var_out).pack(
            side="left", fill="x", expand=True, padx=(6, 6)
        )
        ttk.Button(row, text="浏览…", width=7, command=self.browse_out).pack(
            side="left"
        )
        row = ttk.Frame(box)
        row.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(row, text="打开目录", command=self.open_out).pack(side="left")
        ttk.Button(row, text="清理生成物", command=self.clean_output).pack(
            side="left", padx=(6, 0)
        )

        # Basic -------------------------------------------------------
        box = ttk.LabelFrame(parent, text="基础参数")
        box.pack(fill="x", pady=(0, 8))
        box.columnconfigure(1, weight=1)
        box.columnconfigure(3, weight=1)

        ttk.Label(box, text="数量").grid(row=0, column=0, sticky="w",
                                          padx=(8, 4), pady=(6, 2))
        ttk.Spinbox(
            box, from_=1, to=90, width=7, textvariable=self.var_count
        ).grid(row=0, column=1, sticky="w", pady=(6, 2))
        ttk.Label(box, text="随机种子").grid(row=0, column=2, sticky="e",
                                             padx=(8, 4), pady=(6, 2))
        ttk.Entry(box, width=14, textvariable=self.var_seed).grid(
            row=0, column=3, sticky="w", padx=(0, 8), pady=(6, 2)
        )

        ttk.Label(box, text="结束日期").grid(row=1, column=0, sticky="w",
                                             padx=(8, 4), pady=2)
        ttk.Entry(box, width=12, textvariable=self.var_end).grid(
            row=1, column=1, sticky="w", pady=2
        )
        ttk.Label(box, text="窗口天数").grid(row=1, column=2, sticky="e",
                                             padx=(8, 4), pady=2)
        ttk.Spinbox(
            box, from_=1, to=365, width=7, textvariable=self.var_days
        ).grid(row=1, column=3, sticky="w", padx=(0, 8), pady=2)
        ttk.Label(
            box, text="结束日期留空 = 昨天；窗口默认 90 天",
            style="Hint.TLabel",
        ).grid(row=2, column=0, columnspan=4, sticky="w",
               padx=8, pady=(0, 2))

        ttk.Label(box, text="排除日期").grid(row=3, column=0, sticky="w",
                                             padx=(8, 4), pady=(4, 8))
        ttk.Entry(box, textvariable=self.var_exclude).grid(
            row=3, column=1, columnspan=3, sticky="we",
            padx=(0, 8), pady=(4, 8)
        )
        ttk.Label(
            box, text="逗号分隔，如 2026-10-01,2026-10-04",
            style="Hint.TLabel",
        ).grid(row=4, column=0, columnspan=4, sticky="w",
               padx=8, pady=(0, 6))

        # Sport -------------------------------------------------------
        box = ttk.LabelFrame(parent, text="运动参数")
        box.pack(fill="x", pady=(0, 8))
        for col in (1, 3):
            box.columnconfigure(col, weight=1)

        ttk.Label(box, text="时长下限").grid(row=0, column=0, sticky="w",
                                             padx=(8, 4), pady=(6, 2))
        ttk.Spinbox(
            box, from_=60, to=7200, width=8, textvariable=self.var_min_duration
        ).grid(row=0, column=1, sticky="w", pady=(6, 2))
        ttk.Label(box, text="时长上限").grid(row=0, column=2, sticky="e",
                                             padx=(8, 4), pady=(6, 2))
        ttk.Spinbox(
            box, from_=60, to=7200, width=8, textvariable=self.var_max_duration
        ).grid(row=0, column=3, sticky="w", padx=(0, 8), pady=(6, 2))

        ttk.Label(box, text="里程下限").grid(row=1, column=0, sticky="w",
                                             padx=(8, 4), pady=2)
        ttk.Spinbox(
            box, from_=3000, to=42000, width=8, textvariable=self.var_min_distance
        ).grid(row=1, column=1, sticky="w", pady=2)
        ttk.Label(box, text="里程上限").grid(row=1, column=2, sticky="e",
                                             padx=(8, 4), pady=2)
        ttk.Spinbox(
            box, from_=3000, to=42000, width=8, textvariable=self.var_max_distance
        ).grid(row=1, column=3, sticky="w", padx=(0, 8), pady=2)
        ttk.Label(
            box, text="默认 1500–1790 秒 / 3050–3160 米（25–30 分钟、略超 3 km）",
            style="Hint.TLabel",
        ).grid(row=2, column=0, columnspan=4, sticky="w",
               padx=8, pady=(2, 8))

        # Options -----------------------------------------------------
        box = ttk.LabelFrame(parent, text="选项")
        box.pack(fill="x", pady=(0, 8))
        ttk.Checkbutton(
            box, text="生成 ZIP 压缩包", variable=self.var_make_zip
        ).pack(anchor="w", padx=8, pady=(6, 0))
        ttk.Checkbutton(
            box, text="生成后自动校验", variable=self.var_auto_verify
        ).pack(anchor="w", padx=8, pady=2)
        ttk.Checkbutton(
            box, text="覆盖同名文件（不清理其他旧文件）", variable=self.var_overwrite
        ).pack(anchor="w", padx=8, pady=(2, 8))

        # Advanced ----------------------------------------------------
        advanced = ttk.LabelFrame(parent, text="高级（Keep 导入被拒时再试）")
        advanced.pack(fill="x", pady=(0, 8))
        ttk.Checkbutton(
            advanced, text="追加 timer stop 事件", variable=self.var_stop_event
        ).pack(anchor="w", padx=8, pady=(6, 0))
        ttk.Checkbutton(
            advanced, text="追加 file_creator 消息", variable=self.var_file_creator
        ).pack(anchor="w", padx=8, pady=2)
        row = ttk.Frame(advanced)
        row.pack(fill="x", padx=8, pady=(2, 8))
        ttk.Label(row, text="厂商 ID").pack(side="left")
        ttk.Entry(row, width=8, textvariable=self.var_manufacturer).pack(
            side="left", padx=(4, 10)
        )
        ttk.Label(row, text="产品 ID").pack(side="left")
        ttk.Entry(row, width=8, textvariable=self.var_product).pack(
            side="left", padx=(4, 0)
        )

        # Actions -----------------------------------------------------
        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(2, 10))
        self.btn_preview = ttk.Button(
            actions, text="预览计划", command=self.preview_plan
        )
        self.btn_preview.grid(row=0, column=0, sticky="we", padx=(0, 4))
        self.btn_generate = ttk.Button(
            actions,
            text="开始生成",
            style="Generate.TButton",
            command=self.start_generate,
        )
        self.btn_generate.grid(row=0, column=1, sticky="we", padx=4)
        self.btn_stop = ttk.Button(
            actions, text="停止", command=self.stop_generation, state="disabled"
        )
        self.btn_stop.grid(row=0, column=2, sticky="we", padx=(4, 0))
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        actions.columnconfigure(2, weight=1)

        self.btn_verify = ttk.Button(
            parent, text="校验当前输出目录", command=self.start_verify
        )
        self.btn_verify.pack(fill="x", pady=(0, 10))

    def _build_bottom(self, main: ttk.Frame) -> None:
        bottom = ttk.Frame(main)
        bottom.grid(row=1, column=0, columnspan=2, sticky="we", pady=(10, 0))
        bottom.columnconfigure(1, weight=1)
        ttk.Label(bottom, textvariable=self.var_status).grid(
            row=0, column=0, sticky="w", padx=(0, 10)
        )
        self.progress = ttk.Progressbar(
            bottom, mode="determinate", maximum=30, value=0
        )
        self.progress.grid(row=0, column=1, sticky="we", padx=(0, 10))
        ttk.Button(bottom, text="打开 ZIP 位置", command=self.open_zip).grid(
            row=0, column=2, sticky="e"
        )

    def _build_log_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab, text="运行日志")
        self.log_text = ScrolledText(
            tab, wrap="word", font=FONT_LOG, state="disabled", height=20
        )
        self.log_text.pack(fill="both", expand=True)
        for level, color in LOG_COLORS.items():
            self.log_text.tag_configure(level, foreground=color)
        self.log_text.tag_configure("heading", font=("Microsoft YaHei UI", 10, "bold"))
        toolbar = ttk.Frame(tab)
        toolbar.pack(fill="x", pady=(6, 0))
        ttk.Button(toolbar, text="清空日志", command=self.clear_log).pack(side="right")

    def _build_verify_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab, text="校验结果")
        top = ttk.Frame(tab)
        top.pack(fill="x", pady=(0, 6))
        self.verify_label = ttk.Label(top, text="尚未校验", style="Hint.TLabel")
        self.verify_label.pack(side="left")
        ttk.Checkbutton(
            top, text="与样例结构对比", variable=self.var_compare_samples
        ).pack(side="right")

        columns = ("file", "date", "start", "duration", "distance", "records", "status")
        self.tree = ttk.Treeview(tab, columns=columns, show="headings", height=16)
        headings = {
            "file": ("文件", 250),
            "date": ("日期", 90),
            "start": ("开始", 130),
            "duration": ("时长", 80),
            "distance": ("里程", 80),
            "records": ("点数", 60),
            "status": ("状态", 70),
        }
        for column, (text, width) in headings.items():
            self.tree.heading(column, text=text)
            self.tree.column(column, width=width, anchor="w", stretch=False)
        self.tree.column("file", stretch=True)
        scroll = ttk.Scrollbar(tab, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _build_route_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(tab, text="路线预览")
        top = ttk.Frame(tab)
        top.pack(fill="x", pady=(0, 4))
        ttk.Label(
            top,
            text="蓝色为第一条记录的 GPS 轨迹，绿色圆点为起点（400 m 操场，逆时针）",
            style="Hint.TLabel",
        ).pack(side="left")
        ttk.Button(top, text="刷新", command=self.draw_route).pack(side="right")
        self.route_canvas = tk.Canvas(tab, background="white", highlightthickness=1,
                                      highlightbackground="#cccccc")
        self.route_canvas.pack(fill="both", expand=True)
        self.route_canvas.bind("<Configure>", lambda _event: self.draw_route())

    def _bind_events(self) -> None:
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.report_callback_exception = self._report_exception
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    # -- settings <-> widgets -----------------------------------------
    def _apply_settings(self) -> None:
        settings = self.settings
        self.var_out.set(settings.out_dir or str(app_dir() / "output"))
        self.var_count.set(str(settings.count))
        self.var_seed.set(str(settings.seed))
        self.var_days.set(str(settings.days))
        self.var_end.set(settings.end_date)
        self.var_exclude.set(settings.exclude_dates)
        self.var_min_duration.set(str(settings.min_duration))
        self.var_max_duration.set(str(settings.max_duration))
        self.var_min_distance.set(str(settings.min_distance_m))
        self.var_max_distance.set(str(settings.max_distance_m))
        self.var_make_zip.set(settings.make_zip)
        self.var_auto_verify.set(settings.auto_verify)
        self.var_overwrite.set(settings.overwrite)
        self.var_compare_samples.set(settings.compare_samples)
        self.var_stop_event.set(settings.with_stop_event)
        self.var_file_creator.set(settings.with_file_creator)
        self.var_manufacturer.set(str(settings.manufacturer))
        self.var_product.set(str(settings.product))

    def _int_from(self, var: tk.StringVar, default: int) -> int:
        try:
            return int(var.get().strip())
        except (TypeError, ValueError):
            return default

    def _current_settings(self) -> Settings:
        return Settings(
            out_dir=self.var_out.get().strip() or str(app_dir() / "output"),
            count=self._int_from(self.var_count, gen.DEFAULT_COUNT),
            seed=self._int_from(self.var_seed, gen.DEFAULT_SEED),
            days=self._int_from(self.var_days, gen.DEFAULT_DAYS),
            end_date=self.var_end.get().strip(),
            exclude_dates=self.var_exclude.get().strip(),
            min_duration=self._int_from(self.var_min_duration, gen.MIN_DURATION_S),
            max_duration=self._int_from(self.var_max_duration, gen.MAX_DURATION_S),
            min_distance_m=self._int_from(
                self.var_min_distance, gen.MIN_DISTANCE_CM // 100
            ),
            max_distance_m=self._int_from(
                self.var_max_distance, gen.MAX_DISTANCE_CM // 100
            ),
            make_zip=self.var_make_zip.get(),
            with_stop_event=self.var_stop_event.get(),
            with_file_creator=self.var_file_creator.get(),
            manufacturer=self._int_from(self.var_manufacturer, 255),
            product=self._int_from(self.var_product, 65535),
            auto_verify=self.var_auto_verify.get(),
            compare_samples=self.var_compare_samples.get(),
            overwrite=self.var_overwrite.get(),
        )

    def _save_settings(self) -> None:
        try:
            self.settings = self._current_settings()
            self.store.save(self.settings)
        except Exception:
            pass

    # -- logging -------------------------------------------------------
    def _log(self, message: str, level: str = "info") -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n", level)
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > 4000:
            self.log_text.delete("1.0", "1000.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _log_welcome(self) -> None:
        self._log(f"{APP_TITLE} v{APP_VERSION} 已就绪。", "heading")
        self._log(f"Python: {sys.version.split()[0]}    设置: {self.store.path}", "muted")
        self._log("")
        self._log("建议流程：", "info")
        self._log("  1. 把“数量”改为 1、输出目录改为 pilot，点“开始生成”；", "info")
        self._log("  2. 把试点 FIT 导入 Keep，核对日期/时长/里程/轨迹/分段；", "info")
        self._log("  3. 确认正常后，数量改回 30，输出目录改回 output，再批量生成。", "info")
        self._log("")
        self._log("提示：生成记录仅限个人使用，可能违反 Keep 服务条款；"
                  "请勿用于分享、排名、保险或健康证明。", "warn")
        self._log("")

    # -- validation ----------------------------------------------------
    def _read_options(self) -> gen.GenOptions | None:
        try:
            count = int(self.var_count.get().strip())
            seed = int(self.var_seed.get().strip())
            days = int(self.var_days.get().strip())
            min_duration = int(self.var_min_duration.get().strip())
            max_duration = int(self.var_max_duration.get().strip())
            min_distance = int(self.var_min_distance.get().strip())
            max_distance = int(self.var_max_distance.get().strip())
            manufacturer = int(self.var_manufacturer.get().strip())
            product = int(self.var_product.get().strip())
        except ValueError:
            messagebox.showerror(
                "参数错误", "数量、种子、天数、时长、里程、厂商/产品 ID 必须是整数。"
            )
            return None

        if count < 1:
            messagebox.showerror("参数错误", "数量至少为 1。")
            return None
        if count > 90:
            messagebox.showerror("参数错误", "数量最多 90 条（窗口天数内每天最多 1 条）。")
            return None
        if days < count:
            messagebox.showerror("参数错误", f"{days} 天的窗口放不下 {count} 条记录。")
            return None
        if min_duration < 60:
            messagebox.showerror("参数错误", "时长下限至少 60 秒。")
            return None
        if max_duration < min_duration:
            messagebox.showerror("参数错误", "时长上限不能小于下限。")
            return None
        if min_distance < 3000:
            messagebox.showerror("参数错误", "里程下限不能小于 3000 米。")
            return None
        if max_distance < min_distance:
            messagebox.showerror("参数错误", "里程上限不能小于下限。")
            return None
        if not (0 <= manufacturer <= 65535 and 0 <= product <= 65535):
            messagebox.showerror("参数错误", "厂商/产品 ID 必须在 0–65535 之间。")
            return None

        end_date = self.var_end.get().strip() or None
        if end_date is not None:
            try:
                date.fromisoformat(end_date)
            except ValueError:
                messagebox.showerror("参数错误", "结束日期格式应为 YYYY-MM-DD，或留空。")
                return None

        exclude = self.var_exclude.get().strip() or None
        if exclude is not None:
            try:
                gen.parse_exclude_dates(exclude)
            except ValueError:
                messagebox.showerror(
                    "参数错误", "排除日期格式应为 YYYY-MM-DD，用英文逗号分隔。"
                )
                return None

        out_dir = Path(self.var_out.get().strip() or "output").expanduser()
        options = gen.GenOptions(
            out=str(out_dir),
            count=count,
            seed=seed,
            days=days,
            end_date=end_date,
            exclude_dates=exclude,
            min_duration=min_duration,
            max_duration=max_duration,
            min_distance_m=min_distance,
            max_distance_m=max_distance,
            force=self.var_overwrite.get(),
            no_zip=not self.var_make_zip.get(),
            with_stop_event=self.var_stop_event.get(),
            with_file_creator=self.var_file_creator.get(),
            manufacturer=manufacturer,
            product=product,
        )
        try:
            gen.validate_options(options)
            gen.plan_runs(options)
        except gen.KeepBreakerError as exc:
            messagebox.showerror("参数错误", str(exc))
            return None
        except ValueError as exc:
            messagebox.showerror("参数错误", f"日期无效：{exc}")
            return None
        return options

    # -- actions -------------------------------------------------------
    def browse_out(self) -> None:
        initial = self.var_out.get().strip() or str(app_dir())
        chosen = filedialog.askdirectory(initialdir=initial, title="选择输出目录")
        if chosen:
            self.var_out.set(chosen)

    def open_out(self) -> None:
        target = Path(self.var_out.get().strip() or "output").expanduser()
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("打开目录失败", str(exc))

    def open_zip(self) -> None:
        out_dir = Path(self.var_out.get().strip() or "output").expanduser()
        archive = None
        if self.last_result is not None and self.last_result.archive is not None:
            archive = self.last_result.archive
        else:
            zips = sorted(out_dir.glob("keep_fit_*.zip"))
            archive = zips[-1] if zips else None
        if archive is None or not archive.exists():
            messagebox.showinfo("没有 ZIP", "当前输出目录里没有 keep_fit_*.zip。")
            return
        try:
            subprocess.Popen(["explorer", "/select,", str(archive)])
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc))

    def preview_plan(self) -> None:
        options = self._read_options()
        if options is None:
            return
        try:
            start_day, end_day, specs = gen.plan_runs(options)
        except gen.KeepBreakerError as exc:
            messagebox.showerror("参数错误", str(exc))
            return
        total_km = sum(spec.distance_cm for spec in specs) / 100000.0
        total_time = sum(spec.duration_s for spec in specs)
        self._log("", "info")
        self._log(
            f"计划：{start_day} ~ {end_day}，{len(specs)} 条，"
            f"{total_km:.2f} km，{gen.fmt_hms(total_time)}",
            "heading",
        )
        for spec in specs:
            self._log(
                f"  {spec.start_local:%Y-%m-%d %H:%M:%S}  "
                f"{gen.fmt_hms(spec.duration_s):>7}  "
                f"{spec.distance_cm / 100000.0:5.2f} km  "
                f"{len(gen.build_run(spec).timestamps)} 点"
            )
        self.notebook.select(0)
        self.var_status.set("计划预览完成（未写文件）")

    def _confirm_cleanup(self, out_dir: Path) -> bool:
        artifacts = gen.generated_artifacts(out_dir)
        fits = [path for path in artifacts if path.suffix.lower() == ".fit"]
        if not fits:
            return True
        size_kb = sum(path.stat().st_size for path in artifacts) / 1024.0
        detail = (
            f"输出目录：{out_dir}\n\n"
            f"已有 {len(fits)} 个 .fit 文件（以及 manifest/summary/zip），"
            f"合计约 {size_kb:.0f} KB。\n\n"
            "是否先删除这些由 KeepBreaker 生成的文件，再重新生成？\n"
            "此操作只删除 activity_*.fit、manifest.csv、summary.txt、"
            "keep_fit_*.zip、track_preview.png，不会动其他文件。"
        )
        return messagebox.askyesno(
            "清理旧生成文件", detail, icon="warning", parent=self.root
        )

    def start_generate(self) -> None:
        if self.running:
            return
        options = self._read_options()
        if options is None:
            return
        out_dir = Path(options.out)

        if self._confirm_cleanup(out_dir):
            removed = gen.clean_generated_artifacts(out_dir)
            if removed:
                self._log(f"已清理 {len(removed)} 个旧生成文件。", "warn")
                options.force = True
        else:
            self._log("已取消生成。", "muted")
            return

        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            probe = out_dir / ".keepbreaker_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            messagebox.showerror(
                "输出目录不可写",
                f"{out_dir}\n\n{exc}\n\n请换一个目录（例如文档目录）。",
            )
            return

        self._save_settings()
        self._set_running(True, "generate")
        self.progress.configure(maximum=max(1, options.count), value=0)
        self.var_status.set(f"正在生成 0/{options.count} …")
        self._log("", "info")
        self._log(
            f"开始生成：{options.count} 条 → {out_dir}",
            "heading",
        )
        self.cancel_event.clear()
        self.worker = threading.Thread(
            target=self._generate_worker, args=(options,), daemon=True
        )
        self.worker.start()

    def _generate_worker(self, options: gen.GenOptions) -> None:
        def progress(index: int, total: int, data: gen.RunData) -> None:
            self.events.put(
                (
                    "progress",
                    index,
                    total,
                    gen.fit_filename(data),
                    data.spec.duration_s,
                    data.spec.distance_cm,
                    len(data.timestamps),
                )
            )

        try:
            result = gen.generate(
                options,
                progress=progress,
                should_cancel=self.cancel_event.is_set,
            )
            self.events.put(("generated", result))
        except gen.GenerationCancelled as exc:
            self.events.put(("cancelled", exc.written))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self.events.put(("error", str(exc)))

    def stop_generation(self) -> None:
        if not self.running or self.task != "generate":
            return
        self.cancel_event.set()
        self.var_status.set("正在停止 …")
        self._log("收到停止请求，将在当前记录写完后停止。", "warn")

    def start_verify(self, silent: bool = False) -> None:
        if self.running:
            return
        out_dir = Path(self.var_out.get().strip() or "output").expanduser()
        if not list(out_dir.glob("activity_*.fit")):
            if not silent:
                messagebox.showinfo("没有记录", f"{out_dir} 里没有 activity_*.fit 文件。")
            return
        expected = self._int_from(self.var_count, len(list(out_dir.glob("activity_*.fit"))))
        samples_dir = None
        if self.var_compare_samples.get():
            for name in ("samples", "运动记录示例"):
                candidate = app_dir() / name
                if candidate.is_dir() and list(candidate.glob("*.fit")):
                    samples_dir = candidate
                    break
        self._set_running(True, "verify")
        self.var_status.set("正在校验 …")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.worker = threading.Thread(
            target=self._verify_worker,
            args=(out_dir, expected, samples_dir),
            daemon=True,
        )
        self.worker.start()

    def _verify_worker(
        self, out_dir: Path, expected_count: int, samples_dir: Path | None
    ) -> None:
        try:
            fingerprint = (
                ver.sample_fingerprint_from(samples_dir)
                if samples_dir is not None
                else None
            )
            report = ver.verify_batch(
                out_dir,
                sample_fingerprint=fingerprint,
                expected_count=expected_count,
            )
            self.events.put(("verified", report))
        except Exception as exc:  # noqa: BLE001
            self.events.put(("verify_error", str(exc)))

    def clean_output(self) -> None:
        out_dir = Path(self.var_out.get().strip() or "output").expanduser()
        artifacts = gen.generated_artifacts(out_dir)
        if not artifacts:
            messagebox.showinfo("无需清理", f"{out_dir} 里没有生成文件。")
            return
        size_kb = sum(path.stat().st_size for path in artifacts) / 1024.0
        names = "\n".join(path.name for path in artifacts[:15])
        if len(artifacts) > 15:
            names += f"\n… 共 {len(artifacts)} 个文件"
        if not messagebox.askyesno(
            "清理生成文件",
            f"将删除 {len(artifacts)} 个文件（约 {size_kb:.0f} KB）：\n\n{names}\n\n"
            "只删除 KeepBreaker 的生成物，确定继续？",
            icon="warning",
        ):
            return
        removed = gen.clean_generated_artifacts(out_dir)
        self._log(f"已清理 {len(removed)} 个生成文件。", "warn")
        self._clear_table()
        self.draw_route()
        self.var_status.set("已清理")

    # -- worker events -------------------------------------------------
    def _poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        try:
            self.root.after(120, self._poll)
        except tk.TclError:
            pass

    def _handle_event(self, event: tuple[Any, ...]) -> None:
        kind = event[0]
        if kind == "progress":
            _, index, total, name, duration_s, distance_cm, records = event
            self.progress.configure(mode="determinate", maximum=total, value=index)
            self.var_status.set(f"正在生成 {index}/{total} …")
            self._log(
                f"wrote {name}  {gen.fmt_hms(duration_s)}  "
                f"{distance_cm / 100000.0:.2f} km  {records} records"
            )
        elif kind == "generated":
            self._set_running(False)
            result: gen.GenerationResult = event[1]
            self.last_result = result
            total_km = sum(run.spec.distance_cm for run in result.runs) / 100000.0
            total_time = sum(run.spec.duration_s for run in result.runs)
            if result.archive is not None:
                self._log(f"wrote {result.archive.name}")
            self._log(
                f"完成：{len(result.runs)} 个文件，{total_km:.2f} km，"
                f"{gen.fmt_hms(total_time)}",
                "success",
            )
            self.var_status.set(
                f"完成：{len(result.runs)} 个文件，{total_km:.2f} km"
            )
            self.progress.configure(mode="determinate",
                                    maximum=max(1, len(result.runs)),
                                    value=len(result.runs))
            self.draw_route()
            if self.var_auto_verify.get():
                self.start_verify(silent=True)
            else:
                self.notebook.select(0)
        elif kind == "cancelled":
            self._set_running(False)
            written = event[1]
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
            self._log(f"已停止：写入 {len(written)} 个文件，未生成完整的 zip/summary。",
                      "warn")
            self.var_status.set("已停止")
        elif kind == "error":
            self._set_running(False)
            self._log(f"错误：{event[1]}", "error")
            self.var_status.set("失败")
            messagebox.showerror("生成失败", str(event[1]))
        elif kind == "verified":
            self._set_running(False)
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
            self._show_report(event[1])
        elif kind == "verify_error":
            self._set_running(False)
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
            self._log(f"校验失败：{event[1]}", "error")
            self.var_status.set("校验失败")
            messagebox.showerror("校验失败", str(event[1]))

    def _set_running(self, running: bool, task: str | None = None) -> None:
        self.running = running
        self.task = task if running else None
        state = "disabled" if running else "normal"
        for button in (self.btn_generate, self.btn_preview, self.btn_verify):
            button.configure(state=state)
        stop_state = "normal" if (running and task == "generate") else "disabled"
        self.btn_stop.configure(state=stop_state)

    def _show_report(self, report: ver.VerifyReport) -> None:
        self.last_report = report
        text = ver.format_report(report)
        self._log("", "info")
        for line in text.splitlines():
            self._log(line, "success" if report.passed else "error")
        if report.passed:
            self.verify_label.configure(text="PASS 校验通过", style="Pass.TLabel")
            self.var_status.set("校验通过")
        else:
            self.verify_label.configure(
                text=f"FAIL 共 {len(report.errors)} 个问题", style="Fail.TLabel"
            )
            self.var_status.set("校验未通过")
        self._fill_table(report)
        self.notebook.select(1)

    def _clear_table(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.verify_label.configure(text="尚未校验", style="Hint.TLabel")
        self.last_report = None

    def _fill_table(self, report: ver.VerifyReport) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        if not report.summaries:
            return
        status = "OK" if report.passed else "检查"
        for summary in report.summaries:
            local_start = summary.get("local_start")
            self.tree.insert(
                "",
                "end",
                values=(
                    summary.get("file", ""),
                    summary.get("date", ""),
                    local_start.strftime("%Y-%m-%d %H:%M:%S") if local_start else "",
                    gen.fmt_hms(summary.get("duration_s", 0)),
                    f"{summary.get('distance_m', 0.0):.0f} m",
                    summary.get("records", 0),
                    status,
                ),
            )

    # -- route preview -------------------------------------------------
    def draw_route(self) -> None:
        canvas = getattr(self, "route_canvas", None)
        if canvas is None:
            return
        canvas.delete("all")
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if width < 60 or height < 60:
            return
        out_dir = Path(self.var_out.get().strip() or "output").expanduser()
        files = sorted(out_dir.glob("activity_*.fit"))
        if not files:
            canvas.create_text(
                width / 2, height / 2,
                text="生成记录后在这里显示轨迹",
                fill="#888888",
            )
            return
        try:
            info = ver.parse_fit(files[0])
        except Exception as exc:  # noqa: BLE001
            canvas.create_text(
                width / 2, height / 2, text=f"无法读取 {files[0].name}：{exc}",
                fill="#b00020",
            )
            return
        points: list[tuple[float, float]] = []
        for message in info.by_global(ver.MSG_RECORD):
            lat = message.values.get(0)
            lon = message.values.get(1)
            if lat is None or lon is None:
                continue
            x = (lon / (2**31) * 180.0 - ver.TRACK_CENTER_LON) * ver.M_PER_DEG_LON
            y = (lat / (2**31) * 180.0 - ver.TRACK_CENTER_LAT) * ver.M_PER_DEG_LAT
            points.append((x, y))
        if len(points) < 2:
            canvas.create_text(width / 2, height / 2, text="轨迹点不足",
                               fill="#888888")
            return
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
        scale = min((width - 90) / span, (height - 90) / span)
        center_x = (max(xs) + min(xs)) / 2.0
        center_y = (max(ys) + min(ys)) / 2.0

        def to_pixel(x: float, y: float) -> tuple[float, float]:
            return (
                width / 2 + (x - center_x) * scale,
                height / 2 - (y - center_y) * scale,
            )

        coords: list[float] = []
        for x, y in points:
            px, py = to_pixel(x, y)
            coords.extend((px, py))
        canvas.create_line(*coords, fill="#2a5db0", width=2, smooth=True)
        start_x, start_y = to_pixel(*points[0])
        end_x, end_y = to_pixel(*points[-1])
        canvas.create_oval(start_x - 5, start_y - 5, start_x + 5, start_y + 5,
                           outline="#0a8a0a", width=2)
        canvas.create_text(start_x + 10, start_y - 10, text="起点",
                           fill="#0a8a0a", anchor="w")
        canvas.create_oval(end_x - 3, end_y - 3, end_x + 3, end_y + 3,
                           fill="#b00020", outline="")
        canvas.create_text(
            width / 2, 16,
            text=f"{len(files)} 个文件 · 显示 {files[0].name}",
            fill="#666666",
        )

    def _on_tab_changed(self, _event: tk.Event) -> None:
        try:
            if self.notebook.index("current") == 2:
                self.draw_route()
        except tk.TclError:
            pass

    # -- shutdown / errors ---------------------------------------------
    def _report_exception(self, exc_type: Any, exc_value: Any, tb: Any) -> None:
        text = "".join(traceback.format_exception(exc_type, exc_value, tb))
        self._log(text, "error")
        try:
            (app_dir() / ERROR_LOG_NAME).write_text(text, encoding="utf-8")
        except OSError:
            pass
        messagebox.showerror("程序错误", f"{exc_value}\n\n详情已写入日志。")

    def on_close(self) -> None:
        if self.running:
            if not messagebox.askyesno(
                "正在运行", "生成/校验尚未结束，确定退出？", icon="warning"
            ):
                return
            self.cancel_event.set()
        self._save_settings()
        self.root.destroy()


# ---------------------------------------------------------------------------
# Self check
# ---------------------------------------------------------------------------


def self_check() -> int:
    """Headless-ish smoke test: settings, generation, verification, Tk."""
    test_dir = app_dir() / "_selfcheck_tmp"
    root = None
    try:
        if test_dir.exists():
            shutil.rmtree(test_dir)
        test_dir.mkdir(parents=True)

        store = SettingsStore(test_dir / "settings.json")
        sample = Settings(out_dir=str(test_dir / "out"), count=2)
        store.save(sample)
        loaded = store.load()
        assert loaded.count == 2, "settings round-trip failed"
        assert loaded.out_dir.endswith("out"), "settings out_dir round-trip failed"

        options = gen.GenOptions(
            out=str(test_dir / "out"),
            count=2,
            seed=12345,
            end_date="2026-12-02",
            force=True,
        )
        result = gen.generate(options)
        assert len(result.runs) == 2, "generation produced the wrong count"
        assert result.archive is not None and result.archive.exists(), "zip missing"

        report = ver.verify_batch(test_dir / "out", expected_count=2)
        assert report.passed, f"verification failed: {report.errors}"
        print("  settings: ok")
        print(f"  generate: {len(result.runs)} files, zip ok")
        print("  verify: PASS")

        root = tk.Tk()
        root.withdraw()
        app = KeepBreakerApp(root, SettingsStore(test_dir / "settings.json"))
        root.update_idletasks()
        root.update()
        assert app.var_count.get() == "2"
        root.destroy()
        root = None
        print("  tkinter: window built and destroyed")
        print("SELF-CHECK PASS")
        return 0
    except Exception:
        traceback.print_exc()
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
        print("SELF-CHECK FAIL")
        return 1
    finally:
        try:
            if test_dir.exists():
                shutil.rmtree(test_dir)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="KeepBreaker GUI")
    parser.add_argument("--self-check", action="store_true",
                        help="run headless smoke tests and exit")
    args = parser.parse_args(argv)

    if args.self_check:
        return self_check()

    enable_dpi_awareness()
    root = tk.Tk()
    store = SettingsStore()
    KeepBreakerApp(root, store)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
