from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .config import load_config, save_config
from .instance import InstanceGuard


def _modbus_only(config_path: Path) -> int:
    from .communication.modbus import ModbusBlock
    config = load_config(config_path)
    block = None
    try:
        if not config.plc.enabled:
            raise ValueError("请先在config中设置plc.enabled=true")
        def select(recipe: int, context=None) -> None:
            assert block is not None
            block.publish_angle(None)
            transport = ""
            if context is not None:
                transport = f"，事务号={context.transaction_id}，客户端={context.client_host}:{context.client_port}"
            print(f"收到配方：Top{recipe}{transport}（仅通讯调试，本模式不调用相机）", flush=True)
        block = ModbusBlock(config.plc, select)
        block.start()
        print(f"工位3通讯调试已监听 {block.endpoint[0]}:{block.endpoint[1]}，站号{config.plc.unit_id}，配方地址{config.plc.recipe_address}，结果地址{config.plc.result_address}，角度地址{config.plc.angle_address}；按Ctrl+C结束", flush=True)
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"通讯启动失败：{exc}", flush=True)
        return 2
    finally:
        if block is not None:
            block.stop()


def _check(config_path: Path) -> int:
    try:
        config = load_config(config_path)
        problems = []
        for label, path in (("模型", config.model.model_path), ("算法脚本", config.model.script_path)):
            if not path.is_file():
                problems.append(f"{label}不存在：{path}")
        if config.source_mode == "folder" and not config.replay_dir.is_dir():
            problems.append(f"回放目录不存在：{config.replay_dir}")
        if config.source_mode == "mvs":
            if not config.camera.enabled:
                problems.append("MVS模式要求camera.enabled=true")
            if not config.camera.serial.strip():
                problems.append("MVS模式要求填写相机序列号")
            from .acquisition.mvs_camera import find_mvs_import_dir
            mvs_dir = find_mvs_import_dir(config.camera.mvs_import_dir)
            if mvs_dir is None:
                problems.append(f"未找到MVS Python接口目录：{config.camera.mvs_import_dir}；请安装MVS或在设置中指定MvImport")
        if problems:
            for item in problems:
                print(f"[阻塞] {item}")
            return 2
        print(f"[通过] 配置：{config_path}")
        print(f"[通过] 模型：{config.model.model_path}")
        print(f"[通过] 算法：{config.model.script_path}")
        print(f"[通过] 输入模式：{config.source_mode}")
        print(f"[通过] 通讯：{config.plc.bind_host}:{config.plc.port}，配方地址={config.plc.recipe_address}，结果地址={config.plc.result_address}，角度地址={config.plc.angle_address}")
        return 0
    except Exception as exc:
        print(f"[阻塞] 配置读取失败：{exc}")
        return 2


def _enumerate_cameras(config_path: Path, import_dir: Path | None) -> int:
    try:
        config = load_config(config_path)
        from .acquisition.mvs_camera import MvsCamera

        from .acquisition.mvs_camera import find_mvs_import_dir
        mvs_dir = find_mvs_import_dir(import_dir or config.camera.mvs_import_dir)
        if mvs_dir is None:
            raise FileNotFoundError("未找到MVS Python接口目录，请安装MVS或在设置中指定MvImport")
        camera = MvsCamera(mvs_import_dir=mvs_dir)
        try:
            devices = camera.enumerate_devices()
        finally:
            camera.close()
        print(json.dumps([
            {"serial": item.serial, "model": item.model, "ip": item.ip}
            for item in devices
        ], ensure_ascii=False))
        return 0
    except Exception as exc:
        print(f"相机枚举失败：{exc}", file=sys.stderr)
        return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="减震器工位3实时检测软件")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parents[1] / "config.json")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--enumerate-cameras", action="store_true", help="独立枚举GigE相机，不启动算法运行时")
    parser.add_argument("--mvs-import-dir", type=Path, help="覆盖配置中的MVS Python接口目录")
    parser.add_argument("--modbus-only", action="store_true", help="仅调试通讯，不加载相机和算法")
    args = parser.parse_args()
    config_path = args.config.resolve()
    if not config_path.exists():
        save_config(config_path, load_config(config_path))
        print(f"已创建默认配置：{config_path}")
    if args.check_config:
        return _check(config_path)
    if args.enumerate_cameras:
        return _enumerate_cameras(config_path, args.mvs_import_dir)

    guard = InstanceGuard()
    try:
        if not guard.acquire():
            message = "工位3软件已经运行，请切换到现有窗口操作。"
            print(message, file=sys.stderr)
            if not args.modbus_only:
                try:
                    import tkinter as tk
                    from tkinter import messagebox
                    root = tk.Tk()
                    root.withdraw()
                    messagebox.showwarning("工位3软件", message)
                    root.destroy()
                except Exception:
                    pass
            return 3
        if args.modbus_only:
            return _modbus_only(config_path)
        try:
            import tkinter as tk
            from .gui import Station3App
        except Exception as exc:
            print(f"界面依赖加载失败：{exc}")
            return 2
        root = tk.Tk()
        Station3App(root, config_path)
        root.mainloop()
        return 0
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
