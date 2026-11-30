from __future__ import annotations

"""ONNX hole-counting model validation and inference."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter
from typing import Any, Mapping

import numpy as np
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError


SOURCE_SIZE = 1700
MODEL_SIZE = 1728
PAD = 14
PAD_VALUE = 114
PACKAGE_FILES = frozenset(
    {"model.onnx", "model-config.json", "deployment-manifest.json"}
)
PROJECT_CONTRACTS = {
    "top1": {
        "class_names": ("large", "small"),
        "class_names_zh": ("大圆孔", "小圆孔"),
        "ok_counts": {"large": 6, "small": 6},
    },
    "top2": {
        "class_names": ("rectangle",),
        "class_names_zh": ("矩形孔",),
        "ok_counts": {"rectangle": 6},
    },
}
EXPECTED_ONNX_CONTRACT = {
    "input_name": "images",
    "output_name": "output0",
    "input_shape": [1, 3, MODEL_SIZE, MODEL_SIZE],
    "output_shape": [1, 300, 6],
    "opset": 12,
    "has_nms": True,
}


@dataclass(frozen=True)
class HoleDetection:
    class_id: int
    class_name: str
    class_name_zh: str
    xyxy: tuple[float, float, float, float]
    confidence: float


@dataclass(frozen=True)
class HoleDetectionResult:
    status: str
    project: str
    counts: dict[str, int] | None
    expected_counts: dict[str, int]
    detections: tuple[HoleDetection, ...]
    reason: str
    timings_ms: dict[str, float]
    annotated_image: Image.Image | None

    def metadata(self) -> dict[str, object]:
        return {
            "status": self.status,
            "project": self.project,
            "counts": self.counts,
            "expected_counts": self.expected_counts,
            "reason": self.reason,
            "timings_ms": self.timings_ms,
            "detections": [
                {
                    "class_id": item.class_id,
                    "class_name": item.class_name,
                    "class_name_zh": item.class_name_zh,
                    "xyxy": list(item.xyxy),
                    "confidence": item.confidence,
                }
                for item in self.detections
            ],
        }


def _sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"无法读取模型配置 {path.name}：{exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"模型配置 {path.name} 顶层必须是JSON对象")
    return payload


def _require_file_entry(files: object, name: str, path: Path) -> None:
    if not isinstance(files, Mapping) or set(files) != {
        "model.onnx",
        "model-config.json",
    }:
        raise RuntimeError("部署清单文件表必须恰好绑定模型和配置")
    entry = files.get(name)
    if not isinstance(entry, Mapping) or set(entry) != {"size", "sha256"}:
        raise RuntimeError(f"部署清单中的{name}条目无效")
    if entry.get("size") != path.stat().st_size:
        raise RuntimeError(f"{name}文件大小与部署清单不一致")
    if entry.get("sha256") != _sha256(path):
        raise RuntimeError(f"{name}的SHA-256与部署清单不一致")


def _validate_package(
    package: Path,
) -> tuple[dict[str, object], Path, dict[str, object]]:
    if not package.is_dir():
        raise RuntimeError(f"孔洞模型包目录不存在：{package}")
    actual_files = {path.name for path in package.iterdir()}
    if actual_files != PACKAGE_FILES:
        raise RuntimeError(
            "孔洞模型包必须恰好包含model.onnx、model-config.json、"
            "deployment-manifest.json"
        )
    model_path = package / "model.onnx"
    config_path = package / "model-config.json"
    manifest = _read_json(package / "deployment-manifest.json")
    config = _read_json(config_path)
    if manifest.get("schema_version") != 1 or config.get("schema_version") != 1:
        raise RuntimeError("孔洞模型包schema版本无效")
    project = str(config.get("project"))
    expected = PROJECT_CONTRACTS.get(project)
    if expected is None or manifest.get("project") != project:
        raise RuntimeError("孔洞模型项目无效或配置与清单不一致")
    if (
        tuple(config.get("class_names", ())) != expected["class_names"]
        or tuple(config.get("class_names_zh", ())) != expected["class_names_zh"]
        or config.get("ok_counts") != expected["ok_counts"]
    ):
        raise RuntimeError("孔洞类别或OK数量契约不一致")
    fixed = {
        "source_size": SOURCE_SIZE,
        "model_size": MODEL_SIZE,
        "pad": PAD,
        "pad_value": PAD_VALUE,
        "color_order": "BGR_to_RGB",
        "dtype": "float32",
        "scale": "1/255",
        "opset": 12,
        "nms": True,
        "providers": ["CPUExecutionProvider"],
    }
    if any(config.get(key) != value for key, value in fixed.items()):
        raise RuntimeError("孔洞模型输入尺寸、填充、精度、NMS或CPU契约不一致")
    threshold = config.get("threshold")
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not 0 <= float(threshold) <= 1
    ):
        raise RuntimeError("孔洞模型置信度阈值无效")
    if manifest.get("onnx_contract") != EXPECTED_ONNX_CONTRACT:
        raise RuntimeError("孔洞模型ONNX输入输出契约不一致")
    lock = manifest.get("threshold_lock")
    if (
        not isinstance(lock, Mapping)
        or lock.get("id") != config.get("threshold_lock_id")
        or lock.get("selected_threshold") != threshold
    ):
        raise RuntimeError("孔洞模型阈值锁身份不一致")
    source_weight = manifest.get("source_weight")
    if (
        not isinstance(source_weight, Mapping)
        or source_weight.get("sha256") != config.get("source_weight_sha256")
    ):
        raise RuntimeError("孔洞模型源权重身份不一致")
    _require_file_entry(manifest.get("files"), "model-config.json", config_path)
    _require_file_entry(manifest.get("files"), "model.onnx", model_path)
    if config.get("model_onnx_sha256") != _sha256(model_path):
        raise RuntimeError("孔洞模型配置中的ONNX哈希不一致")
    return config, model_path, manifest


def validate_hole_package(
    package_dir: Path | str,
    expected_project: str | None = None,
) -> str:
    """Validate deployment identity without creating an ONNX Runtime session."""
    config, _model_path, _manifest = _validate_package(Path(package_dir))
    project = str(config["project"])
    if expected_project is not None and project != expected_project:
        raise RuntimeError(
            f"孔洞模型类型错误：实际{project}，要求{expected_project}"
        )
    return project


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\simhei.ttf"),
        Path(r"C:\Windows\Fonts\simsun.ttc"),
    ):
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def _count_reason(
    counts: Mapping[str, int],
    expected_counts: Mapping[str, int],
    chinese_names: Mapping[str, str],
    ok: bool,
) -> str:
    detail = "，".join(
        f"{chinese_names[name]}实际{counts[name]}个/要求{expected}个"
        for name, expected in expected_counts.items()
    )
    prefix = "孔洞数量符合要求" if ok else "孔洞数量不符合要求"
    return f"{prefix}：{detail}"


class HoleDetector:
    def __init__(self, config: Mapping[str, object], session: Any) -> None:
        self.config = dict(config)
        self.session = session
        self.project = str(config["project"])

    @classmethod
    def from_package(
        cls,
        package_dir: Path | str,
        *,
        session_factory: Any | None = None,
    ) -> "HoleDetector":
        config, model_path, _manifest = _validate_package(Path(package_dir))
        if session_factory is None:
            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise RuntimeError(f"缺少ONNX Runtime，无法加载孔洞模型：{exc}") from exc
            session_factory = ort.InferenceSession
        try:
            session = session_factory(
                str(model_path), providers=["CPUExecutionProvider"]
            )
            inputs = session.get_inputs()
            outputs = session.get_outputs()
        except Exception as exc:
            raise RuntimeError(f"创建CPU孔洞模型会话失败：{exc}") from exc
        expected = EXPECTED_ONNX_CONTRACT
        if (
            len(inputs) != 1
            or len(outputs) != 1
            or inputs[0].name != expected["input_name"]
            or list(inputs[0].shape) != expected["input_shape"]
            or inputs[0].type != "tensor(float)"
            or outputs[0].name != expected["output_name"]
            or list(outputs[0].shape) != expected["output_shape"]
            or outputs[0].type != "tensor(float)"
        ):
            raise RuntimeError("ONNX Runtime会话输入输出与孔洞模型契约不一致")
        return cls(config, session)

    def predict(self, image_path: Path | str) -> HoleDetectionResult:
        started = perf_counter()
        timings: dict[str, float] = {}
        expected_counts = dict(self.config["ok_counts"])
        try:
            path = Path(image_path)
            if not path.is_file():
                raise ValueError(f"1700裁图不存在：{path}")
            try:
                with Image.open(path) as source:
                    source.load()
                    image = source.convert("RGB")
            except (OSError, UnidentifiedImageError) as exc:
                raise ValueError(f"1700裁图损坏或无法解码：{path}：{exc}") from exc
            if image.size != (SOURCE_SIZE, SOURCE_SIZE):
                raise ValueError(
                    f"孔洞模型输入尺寸必须是1700×1700，实际为{image.width}×{image.height}"
                )
            loaded = perf_counter()
            rgb = np.asarray(image, dtype=np.uint8)
            padded = np.full(
                (MODEL_SIZE, MODEL_SIZE, 3), PAD_VALUE, dtype=np.uint8
            )
            padded[PAD : PAD + SOURCE_SIZE, PAD : PAD + SOURCE_SIZE] = rgb
            tensor = np.ascontiguousarray(
                padded.transpose(2, 0, 1)[None], dtype=np.float32
            ) / np.float32(255.0)
            preprocessed = perf_counter()
            outputs = self.session.run(
                [EXPECTED_ONNX_CONTRACT["output_name"]],
                {EXPECTED_ONNX_CONTRACT["input_name"]: tensor},
            )
            inferred = perf_counter()
            detections = self._parse(outputs)
            parsed = perf_counter()
            counts = {name: 0 for name in self.config["class_names"]}
            for item in detections:
                counts[item.class_name] += 1
            ok = counts == expected_counts
            chinese = dict(
                zip(self.config["class_names"], self.config["class_names_zh"])
            )
            reason = _count_reason(counts, expected_counts, chinese, ok)
            annotated = self._annotate(image, detections, counts, reason, ok)
            finished = perf_counter()
            timings.update(
                {
                    "image_load": round((loaded - started) * 1000, 3),
                    "preprocess": round((preprocessed - loaded) * 1000, 3),
                    "onnx_inference": round((inferred - preprocessed) * 1000, 3),
                    "parse": round((parsed - inferred) * 1000, 3),
                    "annotate": round((finished - parsed) * 1000, 3),
                    "total": round((finished - started) * 1000, 3),
                }
            )
            return HoleDetectionResult(
                "OK" if ok else "NG",
                self.project,
                counts,
                expected_counts,
                detections,
                reason,
                timings,
                annotated,
            )
        except Exception as exc:
            timings["total"] = round((perf_counter() - started) * 1000, 3)
            reason = f"孔洞模型推理失败：{type(exc).__name__}：{exc}"
            return HoleDetectionResult(
                "ERROR",
                self.project,
                None,
                expected_counts,
                (),
                reason,
                timings,
                None,
            )

    def _parse(self, outputs: object) -> tuple[HoleDetection, ...]:
        if not isinstance(outputs, (list, tuple)) or len(outputs) != 1:
            raise RuntimeError("孔洞模型必须返回恰好一个输出")
        array = np.asarray(outputs[0])
        expected_shape = tuple(EXPECTED_ONNX_CONTRACT["output_shape"])
        if tuple(array.shape) != expected_shape:
            raise RuntimeError(
                f"孔洞模型输出形状错误：{tuple(array.shape)}，要求{expected_shape}"
            )
        if not np.issubdtype(array.dtype, np.floating) or not np.isfinite(array).all():
            raise RuntimeError("孔洞模型输出包含非有限数或不是浮点数")
        names = tuple(self.config["class_names"])
        names_zh = tuple(self.config["class_names_zh"])
        threshold = float(self.config["threshold"])
        detections: list[HoleDetection] = []
        for row in array[0]:
            x1, y1, x2, y2, confidence, raw_class = (
                float(value) for value in row
            )
            class_id = round(raw_class)
            if abs(raw_class - class_id) > 1e-5 or not 0 <= class_id < len(names):
                raise RuntimeError(f"孔洞模型类别编号无效：{raw_class}")
            if not 0 <= confidence <= 1:
                raise RuntimeError(f"孔洞模型置信度无效：{confidence}")
            if confidence < threshold:
                continue
            xyxy = (
                min(1699.0, max(0.0, x1 - PAD)),
                min(1699.0, max(0.0, y1 - PAD)),
                min(1699.0, max(0.0, x2 - PAD)),
                min(1699.0, max(0.0, y2 - PAD)),
            )
            if xyxy[2] <= xyxy[0] or xyxy[3] <= xyxy[1]:
                raise RuntimeError("孔洞模型检测框裁剪后没有有效面积")
            detections.append(
                HoleDetection(
                    class_id,
                    names[class_id],
                    names_zh[class_id],
                    xyxy,
                    confidence,
                )
            )
        return tuple(detections)

    @staticmethod
    def _annotate(
        image: Image.Image,
        detections: tuple[HoleDetection, ...],
        counts: Mapping[str, int],
        reason: str,
        ok: bool,
    ) -> Image.Image:
        annotated = image.copy()
        draw = ImageDraw.Draw(annotated)
        title_font = _font(34)
        label_font = _font(28)
        color = (20, 145, 50) if ok else (210, 35, 35)
        title = ("判定：OK；" if ok else "判定：NG；") + reason
        draw.rectangle((0, 0, SOURCE_SIZE - 1, 58), fill=color)
        draw.text((10, 8), title, font=title_font, fill="white")
        colors = ((220, 30, 30), (20, 120, 255), (180, 80, 20))
        for detection in detections:
            box_color = colors[detection.class_id % len(colors)]
            draw.rectangle(detection.xyxy, outline=box_color, width=5)
            x1, y1, _x2, _y2 = detection.xyxy
            label = f"{detection.class_name_zh} {detection.confidence:.2f}"
            bounds = draw.textbbox((x1, y1), label, font=label_font)
            width = bounds[2] - bounds[0] + 10
            height = bounds[3] - bounds[1] + 8
            top = max(60, y1 - height)
            draw.rectangle((x1, top, min(1699, x1 + width), top + height), fill=box_color)
            draw.text((x1 + 5, top + 2), label, font=label_font, fill="white")
        return annotated
