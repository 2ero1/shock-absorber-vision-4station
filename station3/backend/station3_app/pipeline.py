from __future__ import annotations

import importlib.util
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from time import perf_counter
from typing import Any

from .config import Station3Config


class Station3Algorithm:
    """工位3算法适配器。

    模型和历史算法脚本都作为外部只读组件加载；软件层只负责参数、输入输出和业务状态，
    避免把现场流程逻辑再次复制到第二份代码中。
    """

    def __init__(self, config: Station3Config) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._module = self._load_script(config.model.script_path)
        if not config.model.model_path.is_file():
            raise FileNotFoundError(f"模型文件不存在: {config.model.model_path}")
        from .algorithm.onnx_segmentation import OnnxSegmentationModel
        self.model = OnnxSegmentationModel(config.model.model_path, imgsz=config.model.imgsz)
        self.args = SimpleNamespace(
            imgsz=config.model.imgsz,
            conf=config.model.confidence,
            algorithm1_top1_confidence=config.model.algorithm1_top1_confidence,
            algorithm1_top2_confidence=config.model.algorithm1_top2_confidence,
            algorithm1_target_confidence=config.model.algorithm1_target_confidence,
            algorithm1_class_confidence=config.model.algorithm1_class_confidence,
            algorithm1_candidate_zone_dx_ratio=config.model.algorithm1_candidate_zone_dx_ratio,
            algorithm1_candidate_zone_dy_ratio=config.model.algorithm1_candidate_zone_dy_ratio,
            algorithm1_candidate_zone_width_ratio=config.model.algorithm1_candidate_zone_width_ratio,
            algorithm1_candidate_zone_height_ratio=config.model.algorithm1_candidate_zone_height_ratio,
            algorithm1_candidate_max_radius_ratio=config.model.algorithm1_candidate_max_radius_ratio,
            algorithm1_max_candidates=config.model.algorithm1_max_candidates,
            algorithm1_crop_width_ratio=config.model.algorithm1_crop_width_ratio,
            algorithm1_crop_height_ratio=config.model.algorithm1_crop_height_ratio,
            algorithm1_circle_radius_ratio_min=config.model.algorithm1_circle_radius_ratio_min,
            algorithm1_circle_radius_ratio_max=config.model.algorithm1_circle_radius_ratio_max,
            algorithm2_min_central_count_gap=config.model.algorithm2_min_central_count_gap,
            algorithm2_min_vote_score_gap=config.model.algorithm2_min_vote_score_gap,
            algorithm2_structure_weight=config.model.algorithm2_structure_weight,
            algorithm2_circle_radius_ratio_min=config.model.algorithm2_circle_radius_ratio_min,
            algorithm2_circle_radius_ratio_max=config.model.algorithm2_circle_radius_ratio_max,
            tolerance=config.model.circle_tolerance_ratio,
            device=config.model.device,
            algorithm2_confidence=config.model.algorithm2_confidence,
            algorithm2_crop_radius_ratio=config.model.algorithm2_crop_radius_ratio,
            algorithm2_max_candidates_per_box=config.model.algorithm2_max_candidates_per_box,
            allowed_types=config.allowed_types,
        )

    @staticmethod
    def _load_script(path: Path):
        if not path.is_file():
            raise FileNotFoundError(f"算法脚本不存在: {path}")
        if path.resolve() == Path(__file__).with_name("algorithm").joinpath("entry.py").resolve():
            from .algorithm import entry
            return entry
        name = f"station3_runtime_algorithm_{abs(hash(path))}"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"无法加载算法脚本: {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not hasattr(module, "process_one"):
            raise RuntimeError(f"算法脚本缺少process_one接口: {path}")
        return module

    def process_one(self, image_path: Path, debug_path: Path, recipe: int = 0) -> dict[str, Any]:
        started = perf_counter()
        with self._lock:
            acquired = perf_counter()
            result = self._module.process_one(self.model, image_path, debug_path, self.args, recipe)
        result = dict(result)
        overlay_started = perf_counter()
        if recipe in (1, 2):
            name = str(result.get("class_name", "")).lower()
            family = "top1" if recipe == 1 else "top2"
            mismatch = (
                name not in {"", "none", "error", "mixed"}
                and not name.startswith(family)
            )
            allowed_types = {str(item).lower() for item in self.args.allowed_types}
            admission_mismatch = name in {"top1大l", "top1大r", "top1小l", "top1小r", "top2"} and name not in allowed_types
            if mismatch:
                result.update(result="NG", angle="", plc_angle="", reason=f"当前配方{family}与识别类别{name}不一致")
            elif admission_mismatch:
                result.update(result="NG", angle="", plc_angle="", reason=f"混料（识别类型{name}未在系统设置中准入）")
            result["recipe"] = family
            # 叠加软件配方判定，确保跨配方NG在调试图里也可见。
            from PIL import Image, ImageDraw, ImageFont
            import os
            with Image.open(debug_path) as image:
                image = image.convert("RGB")
                draw = ImageDraw.Draw(image)
                font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
                font = ImageFont.truetype(str(font_path), 48) if font_path.is_file() else ImageFont.load_default()
                sector_text = f"  区域：{result.get('final_sector')}" if recipe == 2 and result.get('final_sector') is not None else ""
                text = f"配方：{family}{sector_text}  角度：{result.get('angle', '')}  判定：{result.get('result', '')}"
                draw.rectangle((0, 0, image.width, 120), fill=(25, 25, 25))
                draw.text((20, 15), text, font=font, fill=(255, 215, 0))
                if mismatch:
                    draw.text((20, 65), "配方与物料不匹配，通讯输出无效角度", font=font, fill=(255, 90, 90))
                elif admission_mismatch:
                    draw.text((20, 65), "识别类型未准入，按混料NG，通讯输出无效角度", font=font, fill=(255, 90, 90))
                image.save(debug_path, quality=92)
        timings = result.setdefault("timings_ms", {})
        timings["adapter_lock_wait"] = round((acquired - started) * 1000, 1)
        timings["adapter_overlay"] = round((perf_counter() - overlay_started) * 1000, 1)
        timings["adapter_total"] = round((perf_counter() - started) * 1000, 1)
        return result
