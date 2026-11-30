from __future__ import annotations

import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .config import load_config, save_config
from .runtime import Station3Runtime


class Station3App:
    def __init__(self, root: tk.Tk, config_path: Path | str) -> None:
        self.root = root
        self.config_path = Path(config_path).resolve()
        self.config = load_config(self.config_path)
        self.runtime = Station3Runtime(self.config_path)
        self.root.title("减震器工位3实时检测")
        self.root.geometry("1180x760")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.vars = {name: tk.StringVar(value=value) for name, value in {
            "source_mode": self.config.source_mode,
            "replay_dir": str(self.config.replay_dir),
            "model_path": str(self.config.model.model_path),
            "serial": self.config.camera.serial,
            "mvs_import_dir": str(self.config.camera.mvs_import_dir),
            "confidence": str(self.config.model.confidence),
            "retention_days": str(self.config.retention_days),
            "retention_max_gb": str(self.config.retention_max_gb),
            "state": "STOPPED",
            "recipe": f"Top{self.config.plc.default_recipe}",
            "decision": "未开始",
            "class_name": "",
            "angle": "",
            "reason": "",
        }.items()}
        self._build()
        self.root.after(200, self._poll)

    def _build(self) -> None:
        top = ttk.Frame(self.root, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="工位3铸字识别与方向检测", font=("Microsoft YaHei UI", 16, "bold")).pack(side="left")
        ttk.Label(top, textvariable=self.vars["state"], width=12, anchor="center").pack(side="right")
        ttk.Label(top, textvariable=self.vars["recipe"], width=10, anchor="center").pack(side="right")

        settings = ttk.LabelFrame(self.root, text="输入与模型配置", padding=8)
        settings.pack(fill="x", padx=10, pady=(0, 8))
        self._row(settings, 0, "输入模式", ttk.Combobox(settings, textvariable=self.vars["source_mode"], values=("folder", "mvs"), state="readonly", width=12))
        replay_entry = ttk.Entry(settings, textvariable=self.vars["replay_dir"], width=70)
        self._row(settings, 1, "回放目录", replay_entry)
        ttk.Button(settings, text="选择", command=self._choose_folder).grid(row=1, column=2, padx=4)
        self._row(settings, 2, "模型文件", ttk.Entry(settings, textvariable=self.vars["model_path"], width=70))
        self._row(settings, 3, "相机序列号", ttk.Entry(settings, textvariable=self.vars["serial"], width=25))
        ttk.Button(settings, text="枚举相机", command=self._enumerate_cameras).grid(row=3, column=2, padx=4)
        self._row(settings, 4, "MVS接口目录", ttk.Entry(settings, textvariable=self.vars["mvs_import_dir"], width=70))
        self._row(settings, 5, "置信度", ttk.Entry(settings, textvariable=self.vars["confidence"], width=12))
        self._row(settings, 6, "图片与日志保留天数", ttk.Entry(settings, textvariable=self.vars["retention_days"], width=12))
        self._row(settings, 7, "数据目录最大容量（GB）", ttk.Entry(settings, textvariable=self.vars["retention_max_gb"], width=12))
        buttons = ttk.Frame(settings)
        buttons.grid(row=8, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Button(buttons, text="保存配置", command=self._save).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="启动", command=self._start).pack(side="left", padx=6)
        ttk.Button(buttons, text="停止", command=self._stop).pack(side="left", padx=6)
        ttk.Button(buttons, text="软件触发", command=self._trigger).pack(side="left", padx=6)

        body = ttk.Panedwindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        left = ttk.Frame(body, padding=8)
        right = ttk.Frame(body, padding=8)
        body.add(left, weight=1)
        body.add(right, weight=2)
        result_box = ttk.LabelFrame(left, text="当前结果", padding=10)
        result_box.pack(fill="x")
        for row, (label, key) in enumerate((("判定", "decision"), ("类别", "class_name"), ("角度", "angle"), ("原因", "reason"))):
            ttk.Label(result_box, text=label + "：").grid(row=row, column=0, sticky="nw", pady=4)
            ttk.Label(result_box, textvariable=self.vars[key], wraplength=300).grid(row=row, column=1, sticky="nw", pady=4)
        self.log = tk.Text(left, height=20, width=52, state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, pady=(10, 0))
        self.preview = ttk.Label(right, text="等待检测图像", anchor="center")
        self.preview.pack(fill="both", expand=True)
        self._preview_image = None

    @staticmethod
    def _row(parent: ttk.Frame, row: int, label: str, widget: tk.Widget) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
        widget.grid(row=row, column=1, sticky="we", pady=3)
        parent.columnconfigure(1, weight=1)

    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(initialdir=self.vars["replay_dir"].get() or str(Path.cwd()))
        if folder:
            self.vars["replay_dir"].set(folder)

    def _save(self) -> None:
        try:
            cfg = load_config(self.config_path)
            cfg = replace(
                cfg,
                source_mode=self.vars["source_mode"].get(),
                replay_dir=Path(self.vars["replay_dir"].get()).resolve(),
                retention_days=int(self.vars["retention_days"].get()),
                retention_max_gb=float(self.vars["retention_max_gb"].get()),
                model=replace(cfg.model, model_path=Path(self.vars["model_path"].get()).resolve(), confidence=float(self.vars["confidence"].get())),
                camera=replace(
                    cfg.camera,
                    enabled=self.vars["source_mode"].get() == "mvs",
                    serial=self.vars["serial"].get().strip(),
                    mvs_import_dir=Path(self.vars["mvs_import_dir"].get()).resolve(),
                ),
            )
            save_config(self.config_path, cfg)
            self.config = cfg
            self._log("配置已保存")
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc))

    def _start(self) -> None:
        if self.runtime.state not in {"STOPPED", "ERROR"}:
            self._log("请先停止当前运行，再启动或重新加载配置")
            return
        self._save()
        try:
            self.runtime = Station3Runtime(self.config_path)
            self.runtime.start()
        except Exception as exc:
            self._log(f"启动失败：{exc}")

    def _enumerate_cameras(self) -> None:
        try:
            from .acquisition.mvs_camera import MvsCamera

            mvs_dir = Path(self.vars["mvs_import_dir"].get()).expanduser().resolve()
            camera = MvsCamera(mvs_import_dir=mvs_dir)
            try:
                devices = camera.enumerate_devices()
            finally:
                camera.close()
            if not devices:
                self._log("未枚举到GigE相机：请检查MVS运行库、网卡IP和相机网线")
                messagebox.showwarning("相机枚举", "当前没有枚举到GigE相机，请检查MVS运行库、网卡IP和相机连接。")
                return
            for device in devices:
                self._log(f"相机：序列号={device.serial} 型号={device.model} IP={device.ip}")
            if len(devices) == 1 and not self.vars["serial"].get().strip():
                self.vars["serial"].set(devices[0].serial)
                self._log(f"已填入唯一相机序列号：{devices[0].serial}")
        except Exception as exc:
            self._log(f"枚举相机失败：{exc}")
            messagebox.showerror("相机枚举失败", str(exc))

    def _stop(self) -> None:
        self.runtime.stop()

    def _trigger(self) -> None:
        self.runtime.trigger()

    def _poll(self) -> None:
        while True:
            event = self.runtime.poll()
            if event is None:
                break
            self._handle_event(event)
        self.root.after(200, self._poll)

    def _handle_event(self, event: dict) -> None:
        if event.get("type") == "state":
            self.vars["state"].set(str(event.get("state", "")))
            if event.get("state") == "PROCESSING":
                self.vars["angle"].set("处理中")
        elif event.get("type") == "recipe":
            self.vars["recipe"].set(f"Top{event['recipe']}")
            self.vars["angle"].set("等待检测")
        elif event.get("type") == "result":
            self.vars["decision"].set("OK" if event.get("ok") else "NG")
            self.vars["class_name"].set(str(event.get("class_name", "")))
            self.vars["angle"].set(str(event.get("angle", "")))
            self.vars["reason"].set(str(event.get("reason", "")))
            self._show_image(Path(event["debug_path"]) if event.get("debug_path") else None)
        if event.get("message") or event.get("type") == "result":
            text = event.get("message") or f"#{event.get('request_id', '')} {event.get('result', '')} {event.get('class_name', '')} {event.get('angle', '')} {event.get('reason', '')}"
            self._log(str(text))

    def _show_image(self, path: Path | None) -> None:
        if path is None or not path.is_file():
            return
        try:
            from PIL import Image, ImageTk
            image = Image.open(path)
            image.thumbnail((760, 620))
            self._preview_image = ImageTk.PhotoImage(image)
            self.preview.configure(image=self._preview_image, text="")
        except Exception as exc:
            self._log(f"预览失败：{exc}")

    def _log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def close(self) -> None:
        self.runtime.stop()
        self.root.destroy()
