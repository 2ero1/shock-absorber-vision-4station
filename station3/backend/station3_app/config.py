from __future__ import annotations

import json
import os
import ipaddress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CameraConfig:
    enabled: bool
    serial: str
    mvs_import_dir: Path
    trigger_source: str
    exposure_time_us: float
    gain: float
    top1_gain: float
    top2_gain: float
    frame_timeout_ms: int


@dataclass(frozen=True)
class ModelConfig:
    model_path: Path
    script_path: Path
    imgsz: int
    confidence: float
    algorithm1_top1_confidence: float
    algorithm1_top2_confidence: float
    algorithm1_target_confidence: float
    algorithm1_class_confidence: dict[str, float]
    algorithm1_candidate_zone_dx_ratio: float
    algorithm1_candidate_zone_dy_ratio: float
    algorithm1_candidate_zone_width_ratio: float
    algorithm1_candidate_zone_height_ratio: float
    algorithm1_candidate_max_radius_ratio: float
    algorithm1_max_candidates: int
    algorithm1_crop_width_ratio: float
    algorithm1_crop_height_ratio: float
    algorithm1_circle_radius_ratio_min: float
    algorithm1_circle_radius_ratio_max: float
    circle_tolerance_ratio: float
    device: str
    algorithm2_confidence: float
    algorithm2_crop_radius_ratio: float
    algorithm2_max_candidates_per_box: int
    algorithm2_min_central_count_gap: int
    algorithm2_min_vote_score_gap: float
    algorithm2_structure_weight: float
    algorithm2_circle_radius_ratio_min: float
    algorithm2_circle_radius_ratio_max: float


@dataclass(frozen=True)
class PlcConfig:
    enabled: bool
    bind_host: str
    port: int
    unit_id: int
    recipe_address: int
    result_address: int
    angle_address: int
    default_recipe: int
    trigger_on_write: bool


@dataclass(frozen=True)
class Station3Config:
    source_mode: str
    replay_dir: Path
    output_dir: Path
    raw_dir: Path | None
    result_dir: Path | None
    keep_source_image: bool
    save_intermediate_images: bool
    retention_days: int
    retention_max_gb: float
    processing_timeout_s: float
    allowed_types: tuple[str, ...]
    camera: CameraConfig
    model: ModelConfig
    plc: PlcConfig


DEFAULT_DATA: dict[str, Any] = {
    "source_mode": "folder",
    "replay_dir": "samples",
    "output_dir": "data",
    "raw_dir": "data/source",
    "result_dir": "data/results",
    "keep_source_image": True,
    "save_intermediate_images": False,
    "retention_days": 30,
    "retention_max_gb": 20.0,
    "processing_timeout_s": 10.0,
    "allowed_types": ["top1小R", "top2"],
    "plc": {
        "enabled": False,
        "bind_host": "127.0.0.1",
        "port": 2000,
        "unit_id": 1,
        "recipe_address": 0,
        "result_address": 1,
        "angle_address": 2,
        "default_recipe": 2,
        "trigger_on_write": True,
    },
    "camera": {
        "enabled": False,
        "serial": "",
        "mvs_import_dir": "vendor/MVS/MvImport",
        "trigger_source": "Software",
        "exposure_time_us": 4000.0,
        "gain": 6.0,
        "top1_gain": 3.0,
        "top2_gain": 6.0,
        "frame_timeout_ms": 3000,
    },
    "model": {
        "model_path": "models/station3.onnx",
        "script_path": "station3_app/algorithm/entry.py",
        "imgsz": 2048,
        "confidence": 0.25,
        "algorithm1_top1_confidence": 0.55,
        "algorithm1_top2_confidence": 0.60,
        "algorithm1_target_confidence": 0.50,
        "algorithm1_class_confidence": {
            "top1大L": 0.50,
            "top1大R": 0.50,
            "top1小L": 0.50,
            "top1小R": 0.50,
            "top2": 0.60,
        },
        "algorithm1_candidate_zone_dx_ratio": 1.32,
        "algorithm1_candidate_zone_dy_ratio": -0.94,
        "algorithm1_candidate_zone_width_ratio": 0.90,
        "algorithm1_candidate_zone_height_ratio": 0.70,
        "algorithm1_candidate_max_radius_ratio": 3.0,
        "algorithm1_max_candidates": 256,
        "algorithm1_crop_width_ratio": 6.0,
        "algorithm1_crop_height_ratio": 2.6,
        "algorithm1_circle_radius_ratio_min": 0.112,
        "algorithm1_circle_radius_ratio_max": 0.121,
        "circle_tolerance_ratio": 0.02,
        "device": "cpu",
        "algorithm2_confidence": 0.25,
        "algorithm2_crop_radius_ratio": 2.65,
        "algorithm2_max_candidates_per_box": 128,
        "algorithm2_min_central_count_gap": 2,
        "algorithm2_min_vote_score_gap": 0.5,
        "algorithm2_structure_weight": 8.0,
        "algorithm2_circle_radius_ratio_min": 0.101,
        "algorithm2_circle_radius_ratio_max": 0.110,
    },
}


def _merge(defaults: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(defaults.get(key), dict):
            merged[key] = _merge(defaults[key], value)
        else:
            merged[key] = value
    return merged


def _path(config_path: Path, value: str | Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    return (config_path.resolve().parent / path).resolve()


def _validate(data: dict[str, Any]) -> None:
    plc = data["plc"]
    if not isinstance(plc, dict):
        raise ValueError("plc必须是配置对象")
    for name in ("enabled", "trigger_on_write"):
        if type(plc[name]) is not bool:
            raise ValueError(f"plc.{name}必须填写true或false")
    try:
        ipaddress.IPv4Address(plc["bind_host"])
    except (ValueError, TypeError) as exc:
        raise ValueError("plc.bind_host必须是本机IPv4地址") from exc
    for name, lower, upper in (("port", 1, 65535), ("unit_id", 1, 247),
                               ("recipe_address", 0, 65535), ("result_address", 0, 65535),
                               ("angle_address", 0, 65535),
                               ("default_recipe", 1, 2)):
        value = plc[name]
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError(f"plc.{name}必须是{lower}到{upper}之间的整数")
    addresses = (plc["recipe_address"], plc["result_address"], plc["angle_address"])
    if len(set(addresses)) != len(addresses):
        raise ValueError("配方、判定结果和角度地址不能重复")
    if data["source_mode"] not in {"folder", "mvs"}:
        raise ValueError("source_mode只能是folder或mvs")
    if type(data["retention_days"]) is not int or not 1 <= data["retention_days"] <= 3650:
        raise ValueError("retention_days必须是1到3650之间的整数")
    if not 0.01 <= float(data["retention_max_gb"]) <= 10000:
        raise ValueError("retention_max_gb必须是0.01到10000之间的数字")
    if not 1.0 <= float(data["processing_timeout_s"]) <= 300.0:
        raise ValueError("processing_timeout_s必须是1到300秒之间的数字")
    allowed_types = data.get("allowed_types")
    valid_types = {"top1大L", "top1大R", "top1小L", "top1小R", "top2"}
    if not isinstance(allowed_types, list) or any(item not in valid_types for item in allowed_types):
        raise ValueError("allowed_types必须是五种允许类型名称的列表")
    camera = data["camera"]
    if float(camera["exposure_time_us"]) <= 0:
        raise ValueError("曝光时间必须大于0")
    for name in ("gain", "top1_gain", "top2_gain"):
        if float(camera[name]) < 0:
            raise ValueError(f"camera.{name}不能小于0")
    if int(camera["frame_timeout_ms"]) <= 0:
        raise ValueError("取图超时必须大于0")
    model = data["model"]
    if int(model["imgsz"]) < 640:
        raise ValueError("模型输入尺寸不能小于640")
    if not 0 < float(model["confidence"]) < 1:
        raise ValueError("模型置信度阈值必须在0到1之间")
    for name in ("algorithm1_top1_confidence", "algorithm1_top2_confidence"):
        if not 0 < float(model[name]) < 1:
            raise ValueError(f"{name}必须在0到1之间")
    if not 0 < float(model["algorithm1_target_confidence"]) < 1:
        raise ValueError("算法1目标区域候选置信度必须在0到1之间")
    class_confidence = model.get("algorithm1_class_confidence")
    valid_class_names = ("top1大L", "top1大R", "top1小L", "top1小R", "top2")
    if not isinstance(class_confidence, dict) or any(name not in class_confidence for name in valid_class_names):
        raise ValueError("algorithm1_class_confidence必须包含五种识别类型")
    for name in valid_class_names:
        if not 0 < float(class_confidence[name]) < 1:
            raise ValueError(f"{name}置信度必须在0到1之间")
    if not 0.5 <= float(model["algorithm1_candidate_zone_dx_ratio"]) <= 2.5:
        raise ValueError("算法1目标候选区横向圆心比例必须在0.5到2.5之间")
    if not -2.0 <= float(model["algorithm1_candidate_zone_dy_ratio"]) <= -0.1:
        raise ValueError("算法1目标候选区纵向圆心比例必须在-2.0到-0.1之间")
    if not 0.2 <= float(model["algorithm1_candidate_zone_width_ratio"]) <= 2.0:
        raise ValueError("算法1目标候选区宽度比例必须在0.2到2.0之间")
    if not 0.2 <= float(model["algorithm1_candidate_zone_height_ratio"]) <= 2.0:
        raise ValueError("算法1目标候选区高度比例必须在0.2到2.0之间")
    if not 1.5 <= float(model["algorithm1_candidate_max_radius_ratio"]) <= 6.0:
        raise ValueError("算法1候选圆心距离上限必须在1.5到6.0倍半径之间")
    if type(model["algorithm1_max_candidates"]) is not int or not 1 <= model["algorithm1_max_candidates"] <= 4096:
        raise ValueError("算法1候选上限必须是1到4096之间的整数")
    if not 3.0 <= float(model["algorithm1_crop_width_ratio"]) <= 8.0:
        raise ValueError("算法1圆后裁剪宽度比例必须在3.0到8.0倍半径之间")
    if not 1.5 <= float(model["algorithm1_crop_height_ratio"]) <= 4.0:
        raise ValueError("算法1圆后裁剪高度比例必须在1.5到4.0倍半径之间")
    if not 0 < float(model["algorithm1_circle_radius_ratio_min"]) < float(model["algorithm1_circle_radius_ratio_max"]):
        raise ValueError("算法1内圆半径比例范围无效")
    if not 0 <= float(model["circle_tolerance_ratio"]) < 1:
        raise ValueError("圆心容差比例必须在0到1之间")
    if not 0 < float(model["algorithm2_confidence"]) < 1:
        raise ValueError("算法2候选置信度必须在0到1之间")
    if not 1.5 <= float(model["algorithm2_crop_radius_ratio"]) <= 4.0:
        raise ValueError("算法2圆心裁剪半径比例必须在1.5到4.0之间")
    if type(model["algorithm2_max_candidates_per_box"]) is not int or not 1 <= model["algorithm2_max_candidates_per_box"] <= 1024:
        raise ValueError("算法2每框候选上限必须是1到1024之间的整数")
    if type(model["algorithm2_min_central_count_gap"]) is not int or not 0 <= model["algorithm2_min_central_count_gap"] <= 128:
        raise ValueError("算法2最小中部候选差值必须是0到128之间的整数")
    if not 0 <= float(model["algorithm2_min_vote_score_gap"]):
        raise ValueError("算法2最小投票值差不能小于0")
    if not 0 <= float(model["algorithm2_structure_weight"]):
        raise ValueError("算法2结构评分权重不能小于0")
    if not 0 < float(model["algorithm2_circle_radius_ratio_min"]) < float(model["algorithm2_circle_radius_ratio_max"]):
        raise ValueError("算法2内圆半径比例范围无效")


def load_config(path: Path | str) -> Station3Config:
    config_path = Path(path)
    if config_path.exists():
        data = json.loads(config_path.read_text(encoding="utf-8"))
    else:
        data = {}
    merged = _merge(DEFAULT_DATA, data)
    plc_data = data.get("plc", {}) if isinstance(data, dict) else {}
    if isinstance(plc_data, dict) and "result_address" not in plc_data:
        used = {merged["plc"]["recipe_address"], merged["plc"]["angle_address"]}
        merged["plc"]["result_address"] = next(address for address in range(65536) if address not in used)
    _validate(merged)
    camera = CameraConfig(
        enabled=bool(merged["camera"]["enabled"]),
        serial=str(merged["camera"]["serial"]),
        mvs_import_dir=_path(config_path, merged["camera"]["mvs_import_dir"]),
        trigger_source=str(merged["camera"]["trigger_source"]),
        exposure_time_us=float(merged["camera"]["exposure_time_us"]),
        gain=float(merged["camera"]["gain"]),
        top1_gain=float(merged["camera"]["top1_gain"]),
        top2_gain=float(merged["camera"]["top2_gain"]),
        frame_timeout_ms=int(merged["camera"]["frame_timeout_ms"]),
    )
    model = ModelConfig(
        model_path=_path(config_path, merged["model"]["model_path"]),
        script_path=_path(config_path, merged["model"]["script_path"]),
        imgsz=int(merged["model"]["imgsz"]),
        confidence=float(merged["model"]["confidence"]),
        algorithm1_top1_confidence=float(merged["model"]["algorithm1_top1_confidence"]),
        algorithm1_top2_confidence=float(merged["model"]["algorithm1_top2_confidence"]),
        algorithm1_target_confidence=float(merged["model"]["algorithm1_target_confidence"]),
        algorithm1_class_confidence={
            name: float(value)
            for name, value in merged["model"]["algorithm1_class_confidence"].items()
        },
        algorithm1_candidate_zone_dx_ratio=float(merged["model"]["algorithm1_candidate_zone_dx_ratio"]),
        algorithm1_candidate_zone_dy_ratio=float(merged["model"]["algorithm1_candidate_zone_dy_ratio"]),
        algorithm1_candidate_zone_width_ratio=float(merged["model"]["algorithm1_candidate_zone_width_ratio"]),
        algorithm1_candidate_zone_height_ratio=float(merged["model"]["algorithm1_candidate_zone_height_ratio"]),
        algorithm1_candidate_max_radius_ratio=float(merged["model"]["algorithm1_candidate_max_radius_ratio"]),
        algorithm1_max_candidates=int(merged["model"]["algorithm1_max_candidates"]),
        algorithm1_crop_width_ratio=float(merged["model"]["algorithm1_crop_width_ratio"]),
        algorithm1_crop_height_ratio=float(merged["model"]["algorithm1_crop_height_ratio"]),
        algorithm1_circle_radius_ratio_min=float(merged["model"]["algorithm1_circle_radius_ratio_min"]),
        algorithm1_circle_radius_ratio_max=float(merged["model"]["algorithm1_circle_radius_ratio_max"]),
        circle_tolerance_ratio=float(merged["model"]["circle_tolerance_ratio"]),
        device=str(merged["model"]["device"]),
        algorithm2_confidence=float(merged["model"]["algorithm2_confidence"]),
        algorithm2_crop_radius_ratio=float(merged["model"]["algorithm2_crop_radius_ratio"]),
        algorithm2_max_candidates_per_box=int(merged["model"]["algorithm2_max_candidates_per_box"]),
        algorithm2_min_central_count_gap=int(merged["model"]["algorithm2_min_central_count_gap"]),
        algorithm2_min_vote_score_gap=float(merged["model"]["algorithm2_min_vote_score_gap"]),
        algorithm2_structure_weight=float(merged["model"]["algorithm2_structure_weight"]),
        algorithm2_circle_radius_ratio_min=float(merged["model"]["algorithm2_circle_radius_ratio_min"]),
        algorithm2_circle_radius_ratio_max=float(merged["model"]["algorithm2_circle_radius_ratio_max"]),
    )
    return Station3Config(
        source_mode=str(merged["source_mode"]),
        replay_dir=_path(config_path, merged["replay_dir"]),
        output_dir=_path(config_path, merged["output_dir"]),
        raw_dir=_path(config_path, merged["raw_dir"]) if merged.get("raw_dir") else None,
        result_dir=_path(config_path, merged["result_dir"]) if merged.get("result_dir") else None,
        keep_source_image=bool(merged["keep_source_image"]),
        save_intermediate_images=bool(merged["save_intermediate_images"]),
        retention_days=int(merged["retention_days"]),
        retention_max_gb=float(merged["retention_max_gb"]),
        processing_timeout_s=float(merged["processing_timeout_s"]),
        allowed_types=tuple(merged["allowed_types"]),
        camera=camera,
        model=model,
        plc=PlcConfig(**merged["plc"]),
    )


def _portable_path(path: Path, base_dir: Path) -> str:
    try:
        return os.path.relpath(path, base_dir)
    except ValueError:
        return str(path)


def _json_ready(config: Station3Config, base_dir: Path) -> dict[str, Any]:
    data = asdict(config)
    data["replay_dir"] = _portable_path(config.replay_dir, base_dir)
    data["output_dir"] = _portable_path(config.output_dir, base_dir)
    data["raw_dir"] = _portable_path(config.raw_dir, base_dir) if config.raw_dir else None
    data["result_dir"] = _portable_path(config.result_dir, base_dir) if config.result_dir else None
    data["camera"]["mvs_import_dir"] = _portable_path(config.camera.mvs_import_dir, base_dir)
    data["model"]["model_path"] = _portable_path(config.model.model_path, base_dir)
    data["model"]["script_path"] = _portable_path(config.model.script_path, base_dir)
    return data


def save_config(path: Path | str, config: Station3Config) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(_json_ready(config, target.parent.resolve()), ensure_ascii=False, indent=2), encoding="utf-8")
