from __future__ import annotations

import inspect
from pathlib import Path
from types import ModuleType
from typing import Any

from .algorithm_loader import load_module_readonly
from .hole_detector import HoleDetector
from ..models import AlgorithmOutcome


def _require_image_file(image_path: Path | str) -> Path:
    path = Path(image_path)
    if not path.is_file():
        raise ValueError(f"算法输入必须是单张图片文件：{path}")
    return path


def _debug_from_result(result: dict[str, Any]) -> Path | None:
    direct = result.get("selected_debug") or result.get("debug_image")
    if direct:
        return Path(str(direct))
    debug_paths = result.get("debug_paths") or {}
    candidate = debug_paths.get("result_annotated") or debug_paths.get("debug_image")
    return Path(str(candidate)) if candidate else None


class Station1Algorithm:
    def __init__(
        self,
        module: ModuleType | Any,
        hole_detectors: dict[str, HoleDetector] | None = None,
    ) -> None:
        self._module = module
        self._hole_detectors = hole_detectors
        self.last_result_count = 0

    @classmethod
    def from_module(cls, module: ModuleType | Any) -> "Station1Algorithm":
        return cls(module)

    @classmethod
    def from_script(
        cls,
        script_path: Path | str,
        top1_package: Path | str,
        top2_package: Path | str,
    ) -> "Station1Algorithm":
        module = load_module_readonly(script_path, "tongxun_station1_algorithm")
        detectors = {
            "config1": HoleDetector.from_package(top1_package),
            "config2": HoleDetector.from_package(top2_package),
        }
        return cls(module, detectors)

    def new_instance(self) -> "Station1Algorithm":
        return type(self)(self._module, self._hole_detectors)

    @staticmethod
    def _original_failure_reason(
        result: dict[str, Any], selected: dict[str, Any], exit_code: int
    ) -> str:
        if result.get("ng_reason") == "cover_type_mismatch":
            return "品种不对应"
        detail = (
            result.get("ng_reason")
            or selected.get("failure_reason")
            or selected.get("fail_reason")
            or selected.get("message")
            or f"原算法退出码{exit_code}"
        )
        return f"原算法未完成孔洞检测前处理：{detail}"

    @staticmethod
    def _with_hole_result(
        result: dict[str, Any],
        hole_metadata: dict[str, object],
        ok: bool,
        reason: str,
        debug_path: Path | None,
    ) -> dict[str, Any]:
        updated = dict(result)
        selected = dict(updated.get("selected_result") or {})
        selected.update(
            {
                "ok": ok,
                "hole_detection": hole_metadata,
                "failure_reason": "" if ok else reason,
                "debug_image": str(debug_path) if debug_path else None,
            }
        )
        updated.update(
            {
                "selected_result": selected,
                "hole_detection": hole_metadata,
                "is_ok": ok,
                "judgement": "OK" if ok else "NG",
                "ng_reason": "" if ok else reason,
                "selected_debug": str(debug_path) if debug_path else updated.get("selected_debug"),
            }
        )
        return updated

    def process_one(
        self,
        image_path: Path | str,
        task_dir: Path | str,
        algorithm: str = "config1",
    ) -> AlgorithmOutcome:
        image = _require_image_file(image_path)
        expected_cover_type = {"config1": "top1", "config2": "top2"}.get(algorithm)
        if expected_cover_type is None:
            raise ValueError("两工位产品类型只允许config1或config2")
        output = Path(task_dir)
        output.mkdir(parents=True, exist_ok=True)
        run_auto = self._module.run_auto
        if "expected_cover_type" in inspect.signature(run_auto).parameters:
            results, exit_code = run_auto(
                str(image),
                str(output),
                False,
                expected_cover_type=expected_cover_type,
            )
        elif algorithm == "config1":
            results, exit_code = run_auto(str(image), str(output), False)
        else:
            raise RuntimeError("工位一算法版本不支持config2运行时切换")
        self.last_result_count = len(results)
        if self.last_result_count != 1:
            raise RuntimeError(f"工位一算法返回{self.last_result_count}条结果，期望1条")
        result = results[0]
        if not isinstance(result, dict):
            raise RuntimeError("工位一原算法结果必须是JSON对象")
        selected = result.get("selected_result") or {}
        if not isinstance(selected, dict):
            raise RuntimeError("工位一原算法selected_result必须是JSON对象")

        # Unit-level legacy modules do not provide deployed detectors. Production
        # always uses from_script(), which requires both signed three-file packages.
        if self._hole_detectors is None:
            return AlgorithmOutcome(
                ok=bool(selected.get("ok", exit_code == 0)),
                debug_path=_debug_from_result(result),
                result_count=1,
                metadata=result,
                error=str(selected.get("fail_reason") or selected.get("message") or ""),
            )

        if not bool(selected.get("ok", exit_code == 0)):
            reason = self._original_failure_reason(result, selected, exit_code)
            return AlgorithmOutcome(
                ok=False,
                debug_path=_debug_from_result(result),
                result_count=1,
                metadata=result,
                error=reason,
            )

        crop_value = result.get("cover_crop_path") or selected.get("cover_crop_path")
        if not crop_value:
            reason = "原算法未提供1700×1700孔洞检测裁图路径"
            return AlgorithmOutcome(
                ok=False,
                debug_path=_debug_from_result(result),
                result_count=1,
                metadata=result,
                error=reason,
            )

        detector = self._hole_detectors[algorithm]
        hole_result = detector.predict(Path(str(crop_value)))
        hole_debug: Path | None = None
        if hole_result.annotated_image is not None:
            hole_debug = output / "hole_detection" / f"{image.stem}_{detector.project}_holes.jpg"
            hole_debug.parent.mkdir(parents=True, exist_ok=True)
            hole_result.annotated_image.save(hole_debug, quality=92, subsampling=0)
        ok = hole_result.status == "OK"
        updated = self._with_hole_result(
            result,
            hole_result.metadata(),
            ok,
            hole_result.reason,
            hole_debug,
        )
        return AlgorithmOutcome(
            ok=ok,
            debug_path=hole_debug or _debug_from_result(result),
            result_count=1,
            metadata=updated,
            error="" if ok else hole_result.reason,
        )


class Station2Algorithm:
    def __init__(self, module: ModuleType | Any, config1_path: Path, config2_path: Path) -> None:
        self._module = module
        self._config1_path = Path(config1_path)
        self._config2_path = Path(config2_path)
        self.last_result_count = 0

    @classmethod
    def from_module(
        cls,
        module: ModuleType | Any,
        config1_path: Path | str,
        config2_path: Path | str,
    ) -> "Station2Algorithm":
        return cls(module, Path(config1_path), Path(config2_path))

    @classmethod
    def from_script(
        cls,
        script_path: Path | str,
        config1_path: Path | str,
        config2_path: Path | str,
    ) -> "Station2Algorithm":
        module = load_module_readonly(script_path, "tongxun_station2_algorithm")
        return cls(module, Path(config1_path), Path(config2_path))

    def process_one(
        self,
        image_path: Path | str,
        algorithm: str,
        task_dir: Path | str,
    ) -> AlgorithmOutcome:
        image = _require_image_file(image_path)
        if algorithm not in {"config1", "config2"}:
            raise ValueError("工位二算法只允许config1或config2")
        output = Path(task_dir)
        output.mkdir(parents=True, exist_ok=True)
        if algorithm == "config1":
            results, exit_code = self._module.run_config1(
                str(image), self._config1_path, str(output)
            )
        else:
            results, exit_code = self._module.run_config2(
                str(image), self._config2_path, str(output)
            )
        self.last_result_count = len(results)
        if self.last_result_count != 1:
            raise RuntimeError(f"工位二算法返回{self.last_result_count}条结果，期望1条")
        result = results[0]
        return AlgorithmOutcome(
            ok=bool(result.get("ok", exit_code == 0)),
            debug_path=_debug_from_result(result),
            result_count=1,
            metadata=result,
            error=str(result.get("fail_reason") or result.get("message") or ""),
        )

