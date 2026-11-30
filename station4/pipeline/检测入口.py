from __future__ import annotations

"""工位4实时/离线统一入口。

采集层只输出一张 BMP，产品类型由 --type（对应软件触发值）决定，之后进入
互相独立的 Top1 或 Top2 算法。默认使用离线回放；--mode sdk 才访问 MVS。
"""

import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np


HERE = Path(__file__).resolve().parent
APP = HERE.parent


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载算法脚本：{path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def config(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"工位4配置不存在：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def capture(args, cfg: dict, out_dir: Path) -> tuple[Path, dict]:
    if args.mode == "replay":
        if not args.image:
            raise ValueError("离线回放必须提供 --image")
        image = Path(args.image).resolve()
        if not image.is_file():
            raise FileNotFoundError(f"回放图像不存在：{image}")
        return image, {"来源": "离线回放", "路径": str(image)}
    import_dir = Path(args.mvs_import_dir or cfg.get("mvs_import_dir", "vendor\\MVS\\MvImport"))
    if not import_dir.is_absolute():
        import_dir = (APP / import_dir).resolve()
    camera_mod = load(APP / "采集" / "相机.py", "station4_mvs_camera")
    runtime_dir = cfg.get("mvs_runtime_dir")
    runtime_dir = Path(runtime_dir) if runtime_dir else None
    if runtime_dir is not None and not runtime_dir.is_absolute():
        runtime_dir = (APP / runtime_dir).resolve()
    camera = camera_mod.MvsCamera(import_dir, runtime_dir)
    serial = args.camera_serial or str(cfg.get("camera_serial", "")).strip()
    if not serial:
        raise ValueError("SDK采集必须配置 camera_serial")
    raw_root = Path(args.raw_dir) if args.raw_dir else out_dir / "Raw"
    if not raw_root.is_absolute():
        raw_root = (out_dir / raw_root).resolve()
    now = datetime.now()
    path = raw_root / now.strftime("%Y%m%d_%H%M%S_%f.bmp")
    try:
        camera.connect(serial, float(args.exposure_us or cfg.get("exposure_time_us", 5000.0)), float(args.gain or cfg.get("gain", 13.0)))
        camera.trigger_save(path, int(args.timeout_ms or cfg.get("frame_timeout_ms", 3000)))
    finally:
        camera.close()
    return path, {"来源": "MVS SDK Software Trigger", "路径": str(path), "序列号": serial, "曝光_us": float(args.exposure_us or cfg.get("exposure_time_us", 5000.0)), "增益": float(args.gain or cfg.get("gain", 13.0))}


def sdk_status(args, cfg: dict) -> dict:
    import_dir = Path(args.mvs_import_dir or cfg.get("mvs_import_dir", "vendor\\MVS\\MvImport"))
    if not import_dir.is_absolute():
        import_dir = (APP / import_dir).resolve()
    mod = load(APP / "采集" / "相机.py", "station4_mvs_camera_status")
    runtime_dir = cfg.get("mvs_runtime_dir")
    runtime_dir = Path(runtime_dir) if runtime_dir else None
    if runtime_dir is not None and not runtime_dir.is_absolute():
        runtime_dir = (APP / runtime_dir).resolve()
    camera = mod.MvsCamera(import_dir, runtime_dir)
    try:
        camera._init()
        devices = camera.sdk.MV_CC_DEVICE_INFO_LIST()
        ret = camera.sdk.MvCamera.MV_CC_EnumDevices(camera.sdk.MV_GIGE_DEVICE, devices)
        if ret != 0:
            raise mod.MvsCameraError(f"枚举GigE相机失败：0x{ret & 0xFFFFFFFF:08x}")
        return {"SDK": "可加载", "MVS目录": str(import_dir), "原生运行库目录": str(getattr(camera.sdk, "STATION4_RUNTIME_DIR", "系统DLL搜索路径")), "GigE设备数": int(devices.nDeviceNum), "目标序列号": str(cfg.get("camera_serial", ""))}
    finally:
        camera.close()


def top1(image: Path, out_dir: Path, cfg: dict) -> dict:
    mod = load(APP / "算法" / "Top1" / "检测.py", "station4_top1_algorithm")
    top1_out = out_dir
    top1_out.mkdir(parents=True, exist_ok=True)
    row = mod.process_one(image, top1_out, float(cfg.get("top1_ring_threshold", 88)))
    face = "正面" if row.get("面别") == "正面" else "反面"
    result = {"嵌体类型": "Top1", "面别": face, "偏转角度_deg": None, "中心偏置等效角误差_deg": None, "流程": "反面门控后结束" if face == "反面" else "正面执行整环双区角度", "算法": "Top1中央内部亮圆圆心+整环双区表层", "原始": row}
    if face == "正面":
        result["偏转角度_deg"] = row.get("偏转角_deg")
        result["中心偏置等效角误差_deg"] = row.get("中心偏置等效角误差_deg")
    result["叠加图"] = row.get("叠加图")
    return result


def top2(image: Path, out_dir: Path, cfg: dict) -> dict:
    mod = load(APP / "算法" / "Top2" / "检测.py", "station4_top2_algorithm")
    return mod.process(image, out_dir, float(cfg.get("top2_pink_threshold", 65.5)))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--type", required=True, choices=("Top1", "Top2"))
    parser.add_argument("--mode", default="replay", choices=("replay", "sdk", "status"))
    parser.add_argument("--image")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--raw-dir")
    parser.add_argument("--config", default=str(APP / "config" / "station4.json"))
    parser.add_argument("--camera-serial")
    parser.add_argument("--mvs-import-dir")
    parser.add_argument("--exposure-us", type=float)
    parser.add_argument("--gain", type=float)
    parser.add_argument("--timeout-ms", type=int)
    args = parser.parse_args()
    acquisition = None
    try:
        out_dir = Path(args.out_dir).resolve()
        cfg = config(Path(args.config))
        if args.mode == "status":
            print(json.dumps({"成功": True, "嵌体类型": args.type, "SDK状态": sdk_status(args, cfg)}, ensure_ascii=False))
            return 0
        out_dir.mkdir(parents=True, exist_ok=True)
        image, acquisition = capture(args, cfg, out_dir)
        result = top1(image, out_dir, cfg) if args.type == "Top1" else top2(image, out_dir, cfg)
        print(json.dumps({"成功": True, "嵌体类型": args.type, "采集": acquisition, "结果": result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        failure = {"成功": False, "嵌体类型": args.type, "错误": f"{type(exc).__name__}: {exc}"}
        if acquisition is not None:
            failure["采集"] = acquisition
        print(json.dumps(failure, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

