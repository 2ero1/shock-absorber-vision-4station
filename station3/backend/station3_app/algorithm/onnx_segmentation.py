from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any, Callable

import cv2
import numpy as np
import onnxruntime as ort


@dataclass
class DetectionResult:
    items: list[dict[str, Any]]
    timings_ms: dict[str, float] = field(default_factory=dict)


def _letterbox(image: np.ndarray, size: int) -> tuple[np.ndarray, float, int, int]:
    h, w = image.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = round(w * scale), round(h * scale)
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    left, top = (size - nw) // 2, (size - nh) // 2
    canvas[top:top + nh, left:left + nw] = resized
    return canvas, scale, left, top


def _nms(boxes: np.ndarray, scores: np.ndarray, iou: float) -> list[int]:
    if len(boxes) == 0:
        return []
    xywh = np.column_stack((boxes[:, 0], boxes[:, 1], boxes[:, 2] - boxes[:, 0], boxes[:, 3] - boxes[:, 1]))
    indices = cv2.dnn.NMSBoxes(xywh.tolist(), scores.astype(float).tolist(), 0.0, float(iou))
    if len(indices) == 0:
        return []
    return [int(index[0] if isinstance(index, (list, tuple, np.ndarray)) else index) for index in indices]


def _decode_dfl(raw: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    # This ONNX export has graph-decoded xywh boxes: 4 box + 5 class + 32 masks.
    n = raw.shape[2]
    grids = []
    strides = []
    for stride in (8, 16, 32):
        y, x = np.meshgrid(np.arange(size // stride), np.arange(size // stride), indexing="ij")
        grids.append(np.stack((x.reshape(-1), y.reshape(-1)), axis=1).astype(np.float32) + 0.5)
        strides.append(np.full(len(grids[-1]), stride, dtype=np.float32))
    anchors = np.concatenate(grids, axis=0)
    stride = np.concatenate(strides, axis=0)
    if anchors.shape[0] != n:
        raise RuntimeError(f"模型输出候选数{n}与输入尺寸{size}不匹配")
    xywh = raw[:, :4, :].transpose(0, 2, 1)[0]
    boxes = np.empty((n, 4), dtype=np.float32)
    boxes[:, 0:2] = xywh[:, 0:2] - xywh[:, 2:4] / 2.0
    boxes[:, 2:4] = xywh[:, 0:2] + xywh[:, 2:4] / 2.0
    scores = 1.0 / (1.0 + np.exp(-raw[:, 4:9, :].transpose(0, 2, 1)[0]))
    coeff = raw[:, 9:, :].transpose(0, 2, 1)[0]
    return boxes, scores, coeff


def _mask_polygon(proto: np.ndarray, coeff: np.ndarray, box: np.ndarray,
                  scale: float, left: int, top: int, width: int, height: int) -> np.ndarray:
    mask = 1.0 / (1.0 + np.exp(-(coeff @ proto.reshape(proto.shape[0], -1)).reshape(proto.shape[1:])))
    mask = cv2.resize(mask, (2048, 2048), interpolation=cv2.INTER_LINEAR)
    x1, y1, x2, y2 = np.round(box).astype(int)
    mask[:max(0, y1)] = 0
    mask[min(mask.shape[0], y2):] = 0
    mask[:, :max(0, x1)] = 0
    mask[:, min(mask.shape[1], x2):] = 0
    binary = (mask > 0.5).astype(np.uint8)
    binary = binary[top:top + round(height * scale), left:left + round(width * scale)]
    if binary.size == 0:
        return np.empty((0, 2), dtype=np.float32)
    binary = cv2.resize(binary, (width, height), interpolation=cv2.INTER_NEAREST)
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return np.empty((0, 2), dtype=np.float32)
    contour = max(contours, key=cv2.contourArea).reshape(-1, 2).astype(np.float32)
    return contour


class OnnxSegmentationModel:
    def __init__(self, model_path: Path, imgsz: int = 2048, providers: list[str] | None = None) -> None:
        self.imgsz = imgsz
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model_path), sess_options=options, providers=providers or ["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def predict(self, source: np.ndarray, imgsz: int = 2048, conf: float = 0.25,
                device: str = "cpu", verbose: bool = False, class_filter: set[int] | None = None,
                include_masks: bool = True, max_candidates: int | None = None,
                class_confidence: dict[int, float] | None = None,
                mask_filter: Callable[[np.ndarray], bool] | None = None) -> list[DetectionResult]:
        del device, verbose
        started = perf_counter()
        image, scale, left, top = _letterbox(source, imgsz)
        tensor = image[:, :, ::-1].transpose(2, 0, 1).astype(np.float32) / 255.0
        prepared = perf_counter()
        outputs = self.session.run(None, {self.input_name: tensor[None]})
        inferred = perf_counter()
        raw, proto = outputs[0], outputs[1]
        boxes, scores, coeff = _decode_dfl(raw, imgsz)
        class_ids = scores.argmax(axis=1)
        confidence = scores.max(axis=1)
        if class_confidence:
            thresholds = np.full(confidence.shape, float(confidence.min()), dtype=np.float32)
            thresholds.fill(float(conf))
            for class_id, threshold in class_confidence.items():
                thresholds[class_ids == int(class_id)] = float(threshold)
            selected = np.flatnonzero(confidence >= thresholds)
        else:
            selected = np.flatnonzero(confidence >= conf)
        if class_filter is not None:
            selected = selected[np.isin(class_ids[selected], list(class_filter))]
        if max_candidates is not None and len(selected) > max_candidates:
            order = np.argsort(confidence[selected])[::-1][:max_candidates]
            selected = selected[order]
        keep = _nms(boxes[selected], confidence[selected], 0.7) if len(selected) else []
        items: list[dict[str, Any]] = []
        h, w = source.shape[:2]
        for index in selected[keep]:
            box = boxes[index].copy()
            box[[0, 2]] = (box[[0, 2]] - left) / scale
            box[[1, 3]] = (box[[1, 3]] - top) / scale
            box[[0, 2]] = np.clip(box[[0, 2]], 0, w - 1)
            box[[1, 3]] = np.clip(box[[1, 3]], 0, h - 1)
            should_build_mask = include_masks and (mask_filter is None or mask_filter(box))
            poly = _mask_polygon(proto[0], coeff[index], boxes[index], scale, left, top, w, h) if should_build_mask else np.empty((0, 2), dtype=np.float32)
            items.append({"class_id": int(class_ids[index]), "confidence": float(confidence[index]),
                          "polygon": poly, "center": (float((box[0] + box[2]) / 2), float((box[1] + box[3]) / 2)),
                          "box": box})
        finished = perf_counter()
        return [DetectionResult(items, {
            "preprocess": (prepared - started) * 1000,
            "forward": (inferred - prepared) * 1000,
            "postprocess": (finished - inferred) * 1000,
        })]
