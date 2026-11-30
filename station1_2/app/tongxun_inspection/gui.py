from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from .config import (
    RuntimeConfig,
    load_runtime_config,
    resolve_release_path,
    save_runtime_config,
)
from .runtime import InspectionController


@dataclass(frozen=True)
class StationResultView:
    status: str
    reason_text: str
    debug_path: Path | None


class ResultViewState:
    def __init__(self) -> None:
        waiting = StationResultView("等待结果", "--", None)
        self._views = {"S1": waiting, "S2": waiting}

    def result_for(self, station: str) -> StationResultView:
        return self._views[station]

    def apply_event(self, event: dict[str, Any]) -> str | None:
        station = event.get("station")
        if event.get("type") != "RESULT" or station not in self._views:
            return None
        reason_text = str(
            event.get("reason")
            or event.get("error")
            or ("检测通过" if event.get("ok") else "检测未通过，未提供原因")
        )
        raw_path = event.get("debug_path")
        debug_path = Path(raw_path) if raw_path else None
        self._views[station] = StationResultView(
            "OK" if event.get("ok") else "NG",
            reason_text,
            debug_path,
        )
        return station


class AppState:
    def __init__(self, controller: Any, config_path: Path | str) -> None:
        self.controller = controller
        self.config_path = Path(config_path)
        self.config = load_runtime_config(self.config_path)

    def set_product_algorithm(self, value: str) -> None:
        if value not in {"config1", "config2"}:
            raise ValueError("两工位产品类型只允许config1或config2")
        self.config = self.config.with_product_algorithm(value)
        save_runtime_config(self.config_path, self.config)
        self.controller.set_product_algorithm(value)

    def save_operator_settings(
        self,
        output_root: str,
        save_intermediate_images: bool,
    ) -> RuntimeConfig:
        normalized_output = output_root.strip()
        if not normalized_output:
            raise ValueError("存图目录不能为空")
        updated = replace(
            self.config,
            output_root=Path(normalized_output),
            debug=replace(self.config.debug, save_intermediate_images=save_intermediate_images),
        )
        save_runtime_config(self.config_path, updated)
        self.config = updated
        self.controller.reload_config()
        return updated

    @property
    def log_directory(self) -> Path:
        return resolve_release_path(self.config_path, self.config.logging.directory)


def open_folder(path: Path | str, opener: Callable[[str], object] | None = None) -> Path:
    target = Path(path).resolve()
    target.mkdir(parents=True, exist_ok=True)
    open_target = opener or getattr(os, "startfile", None)
    if open_target is None:
        raise RuntimeError("当前系统不支持直接打开文件夹")
    open_target(str(target))
    return target


class InspectionApp:
    def __init__(self, root: tk.Tk, config_path: Path) -> None:
        self.root = root
        self.root.title("减震器双工位实时检测")
        self.root.geometry("1240x820")
        self.root.minsize(980, 680)
        self.controller = InspectionController(config_path)
        self.state = AppState(self.controller, config_path)
        config = self.state.config
        self.output_var = tk.StringVar(value=str(config.output_root))
        self.serial_var = tk.StringVar(value=config.station1.camera_serial)
        self.intermediate_var = tk.BooleanVar(value=config.debug.save_intermediate_images)
        self.station1_status = tk.StringVar(value="未启动")
        self.station2_status = tk.StringVar(value="未启动")
        self.last_event = tk.StringVar(value="等待启动")
        self.result_views = ResultViewState()
        self._result_status_vars = {
            "S1": tk.StringVar(value="等待结果"),
            "S2": tk.StringVar(value="等待结果"),
        }
        self._result_reason_vars = {
            "S1": tk.StringVar(value="--"),
            "S2": tk.StringVar(value="--"),
        }
        self._preview_photos: dict[str, ImageTk.PhotoImage] = {}
        self._preview_labels: dict[str, ttk.Label] = {}
        self._running = False
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(200, self._poll_events)

    def _build(self) -> None:
        settings = ttk.LabelFrame(self.root, text="运行设置", padding=10)
        settings.pack(fill="x", padx=12, pady=8)
        ttk.Label(settings, text="存图目录").grid(row=0, column=0, sticky="w")
        ttk.Entry(
            settings, textvariable=self.output_var, width=62, state="readonly"
        ).grid(row=0, column=1, sticky="ew", padx=8)
        output_controls = ttk.Frame(settings)
        output_controls.grid(row=0, column=2, sticky="e")
        ttk.Button(
            output_controls, text="选择目录", command=self._choose_output_folder
        ).pack(side="left")
        ttk.Button(
            output_controls, text="打开目录", command=self._open_output_folder
        ).pack(side="left", padx=(8, 0))
        ttk.Label(settings, text="工位一相机").grid(row=1, column=0, sticky="w", pady=8)
        ttk.Label(settings, textvariable=self.serial_var).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(settings, text="（固定设备）").grid(row=1, column=2, sticky="w")
        folder_controls = ttk.Frame(settings)
        folder_controls.grid(row=2, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Button(
            folder_controls, text="打开工位一结果图", command=lambda: self._open_station_results("station1")
        ).pack(side="left")
        ttk.Button(
            folder_controls, text="打开工位二结果图", command=lambda: self._open_station_results("station2")
        ).pack(side="left")
        ttk.Button(
            folder_controls, text="打开日志目录", command=self._open_log_folder
        ).pack(side="left", padx=8)
        ttk.Checkbutton(settings, text="保存过程图", variable=self.intermediate_var).grid(
            row=3, column=1, sticky="w", padx=8
        )
        ttk.Button(settings, text="保存设置", command=self._save_settings).grid(row=3, column=2, pady=4)
        settings.columnconfigure(1, weight=1)

        stations = ttk.Frame(self.root)
        stations.pack(fill="x", padx=12, pady=4)
        station1 = ttk.LabelFrame(stations, text="工位一 MVS", padding=10)
        station1.pack(side="left", fill="both", expand=True, padx=(0, 6))
        ttk.Label(station1, textvariable=self.station1_status, font=("Microsoft YaHei UI", 12)).pack(anchor="w")
        controls1 = ttk.Frame(station1)
        controls1.pack(fill="x", pady=8)
        ttk.Button(controls1, text="软件触发拍照", command=self._trigger_station1).pack(side="left")
        ttk.Button(controls1, text="重新连接", command=self.controller.reconnect_station1).pack(side="left", padx=8)

        station2 = ttk.LabelFrame(stations, text="工位二 FTP", padding=10)
        station2.pack(side="left", fill="both", expand=True, padx=(6, 0))
        ttk.Label(station2, textvariable=self.station2_status, font=("Microsoft YaHei UI", 12)).pack(anchor="w")

        runtime = ttk.Frame(self.root)
        runtime.pack(fill="x", padx=12, pady=8)
        ttk.Button(runtime, text="启动两个工位", command=self.start).pack(side="left")
        ttk.Button(runtime, text="停止", command=self.stop).pack(side="left", padx=8)
        ttk.Label(runtime, textvariable=self.last_event).pack(side="left", padx=18)

        previews = ttk.Frame(self.root)
        previews.pack(fill="both", expand=True, padx=12, pady=8)
        previews.columnconfigure(0, weight=1)
        previews.columnconfigure(1, weight=1)
        previews.rowconfigure(0, weight=1)
        self._build_result_panel(previews, "S1", "工位一当前结果", 0)
        self._build_result_panel(previews, "S2", "工位二当前结果", 1)

    def _build_result_panel(
        self,
        parent: ttk.Frame,
        station: str,
        title: str,
        column: int,
    ) -> None:
        panel = ttk.LabelFrame(parent, text=title, padding=8)
        panel.grid(row=0, column=column, sticky="nsew", padx=(0, 6) if column == 0 else (6, 0))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)

        preview = ttk.Label(panel, text="尚无结果", anchor="center")
        preview.grid(row=0, column=0, sticky="nsew")
        self._preview_labels[station] = preview

        summary = ttk.Frame(panel, padding=(12, 12, 4, 12))
        summary.grid(row=0, column=1, sticky="ns")
        ttk.Label(summary, text="检测状态", font=("Microsoft YaHei UI", 10)).pack(anchor="w")
        ttk.Label(
            summary,
            textvariable=self._result_status_vars[station],
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(anchor="w", pady=(2, 14))
        ttk.Separator(summary, orient="horizontal").pack(fill="x", pady=(0, 14))
        ttk.Label(summary, text="判定原因", font=("Microsoft YaHei UI", 10)).pack(anchor="w")
        ttk.Label(
            summary,
            textvariable=self._result_reason_vars[station],
            font=("Microsoft YaHei UI", 11),
            wraplength=220,
            justify="left",
        ).pack(anchor="w", pady=(2, 0))

    def _open_folder(self, path: Path) -> None:
        try:
            open_folder(path)
        except Exception as exc:
            messagebox.showerror("打开文件夹失败", str(exc))

    def _open_output_folder(self) -> None:
        self._open_folder(Path(self.output_var.get()))

    def _choose_output_folder(self) -> None:
        selected = filedialog.askdirectory(initialdir=self.output_var.get())
        if selected:
            self.output_var.set(selected)

    def _open_station_results(self, station: str) -> None:
        self._open_folder(Path(self.output_var.get()) / station / "debug")

    def _open_log_folder(self) -> None:
        self._open_folder(self.state.log_directory)

    def _save_settings(self) -> None:
        try:
            self.state.save_operator_settings(
                self.output_var.get(),
                self.intermediate_var.get(),
            )
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        messagebox.showinfo("设置", "设置已保存")

    def _trigger_station1(self) -> None:
        if not self._running:
            messagebox.showwarning("未启动", "请先启动两个工位")
            return
        self.controller.trigger_station1()

    def start(self) -> None:
        if self._running:
            return
        self.controller.start()
        self._running = True
        self.last_event.set("两个工位已启动")

    def stop(self) -> None:
        if not self._running:
            return
        self.controller.stop()
        self._running = False
        self.station1_status.set("已停止")
        self.station2_status.set("已停止")

    def _poll_events(self) -> None:
        for event in self.controller.poll_events():
            station = event.get("station")
            status = str(event.get("type"))
            detail = (
                event.get("reason")
                or event.get("error")
                or event.get("algorithm")
                or event.get("task_id")
                or ""
            )
            if station == "S1":
                self.station1_status.set(f"{status} {detail}")
            elif station == "S2":
                self.station2_status.set(f"{status} {detail}")
            self.last_event.set(f"{station} {status} {detail}")
            result_station = self.result_views.apply_event(event)
            if result_station is not None:
                result = self.result_views.result_for(result_station)
                self._result_status_vars[result_station].set(result.status)
                self._result_reason_vars[result_station].set(result.reason_text)
                if result.debug_path is not None:
                    self._show_station_preview(result_station, result.debug_path)
        self.root.after(200, self._poll_events)

    def _show_station_preview(self, station: str, path: Path) -> None:
        preview = self._preview_labels[station]
        try:
            with Image.open(path) as source:
                image = source.copy()
            width = max(preview.winfo_width() - 16, 360)
            height = max(preview.winfo_height() - 16, 260)
            image.thumbnail((width, height))
            photo = ImageTk.PhotoImage(image)
            self._preview_photos[station] = photo
            preview.configure(image=photo, text="")
        except Exception as exc:
            preview.configure(text=f"预览失败：{exc}", image="")

    def close(self) -> None:
        self.stop()
        self.root.destroy()

