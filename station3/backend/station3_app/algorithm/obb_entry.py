from __future__ import annotations

"""工位3 OBB 算法脚本 v12（T-044）。

链路约定：
- recipe=2（Top2）：整幅原图一次 640 OBB 前向，扇区由文字位置角给出（T-042，不变）。
- recipe=0/1（Top1）：内圆定位 → 以圆心为中心生成覆盖整个工件的矩形（实测折算：
  半宽3.2R、半高1.5R，与现场确认的框一致），矩形外补黑（保证送模画面只有一个
  物料，杜绝邻件字符串检）→ 一次 640 四类 OBB 前向（大L/大R/小L/小R）→ 判定
  合同与原链路一致（仅 top1小R 放行，限位孔须在圆心正右方，角度0 -> PLC角度字1）。

模型与参数文件（发布包 models/ 下，英文路径）：
- models/s3_text_obb.onnx + s3_text_obb.config.json   （Top2）
- models/s1_text_obb4.onnx + s1_text_obb4.config.json （Top1 四类）
"""

import json
import math
import os
from datetime import datetime
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
import onnxruntime as ort

RELEASE_ROOT = Path(__file__).resolve().parents[2]

try:
    from .geometry import fit_inner_circle
except ImportError:  # 本脚本经 _load_script 以独立模块加载，无包上下文
    import sys
    if str(RELEASE_ROOT) not in sys.path:
        sys.path.insert(0, str(RELEASE_ROOT))
    from station3_app.algorithm.geometry import fit_inner_circle

TOP2_MODEL = RELEASE_ROOT / "models" / "s3_text_obb.onnx"
TOP2_CONFIG = RELEASE_ROOT / "models" / "s3_text_obb.config.json"
TOP1_MODEL = RELEASE_ROOT / "models" / "s1_text_obb4.onnx"
TOP1_CONFIG = RELEASE_ROOT / "models" / "s1_text_obb4.config.json"

SECTOR_CENTERS = {1: 30, 2: 150, 3: 270}
SECTOR_OUTPUT_CODES = {1: 3, 2: 2, 3: 1}

TOP2_DEFAULTS = {
    "imgsz": 640,
    "confidence": 0.35,
    "text_center_radius_ratio_min": 1.0,
    "text_center_radius_ratio_max": 3.4,
}
TOP1_DEFAULTS = {
    "imgsz": 640,
    "confidence": 0.5,
    "rect_half_w_ratio": 3.2,   # 裁图矩形半宽（R为内圆半径），实测工件最远特征~2.8R
    "rect_half_h_ratio": 1.5,   # 裁图矩形半高，实测工件半高~1.2R；与现场确认框一致
}
TOP1_CLASS_NAMES = {0: "top1大L", 1: "top1大R", 2: "top1小L", 3: "top1小R"}

_sessions: dict = {}
_params: dict = {}


def _load_params(name: str) -> dict:
    if name in _params:
        return _params[name]
    base = TOP2_DEFAULTS if name == "top2" else TOP1_DEFAULTS
    cfg = TOP2_CONFIG if name == "top2" else TOP1_CONFIG
    params = dict(base)
    if cfg.is_file():
        try:
            params.update(json.loads(cfg.read_text(encoding="utf-8")))
        except Exception:
            pass
    _params[name] = params
    return params


def _get_session(name: str):
    if name in _sessions:
        return _sessions[name]
    params = _load_params(name)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    model = TOP2_MODEL if name == "top2" else TOP1_MODEL
    session = ort.InferenceSession(str(model), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    _sessions[name] = (session, session.get_inputs()[0].name, int(params["imgsz"]))
    return _sessions[name]


def _letterbox(image: np.ndarray, size: int):
    h, w = image.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = round(w * scale), round(h * scale)
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    left, top = (size - nw) // 2, (size - nh) // 2
    canvas[top:top + nh, left:left + nw] = resized
    return canvas, scale, left, top


def _predict_obb(image: np.ndarray, name: str):
    """整图一次OBB前向。返回(全部候选列表, 分段耗时dict)。候选按置信度降序。"""
    session, input_name, imgsz = _get_session(name)
    conf_thr = float(_load_params(name)["confidence"])
    started = perf_counter()
    canvas, scale, left, top = _letterbox(image, imgsz)
    tensor = canvas[:, :, ::-1].transpose(2, 0, 1).astype(np.float32) / 255.0
    prepared = perf_counter()
    raw = session.run(None, {input_name: tensor[None]})[0]
    inferred = perf_counter()
    detections = raw[0].T
    if detections.shape[1] < 6:
        detections = detections.T
    # OBB ONNX 输出布局：nc=1 时 (1,6,N)=cx,cy,w,h,cls得分,angle；
    # nc>1 时 (1,4+nc+1,N)=cx,cy,w,h, 各类得分..., angle（无objectness列）
    cols = detections.shape[1]
    if cols <= 6:
        scores = detections[:, 4:5]
        angles = detections[:, 5:6]
    else:
        nc = cols - 5
        scores = detections[:, 4:4 + nc]
        angles = detections[:, 4 + nc:4 + nc + 1]
    best_score = scores.max(axis=1)
    best_cls = scores.argmax(axis=1).astype(np.float32)
    keep = best_score >= conf_thr
    detections = np.concatenate([
        detections[:, :4][keep],
        best_score[keep, None],
        best_cls[keep, None],
        angles[keep],
    ], axis=1)
    candidates = []
    for row in detections[:200]:
        cx, cy, bw, bh, conf, cls_id, ang = row[:7]
        cls_id = int(cls_id) if name == "top1" else None
        cos, sin = math.cos(float(ang)), math.sin(float(ang))
        cx_o, cy_o = (float(cx) - left) / scale, (float(cy) - top) / scale
        bw_o, bh_o = float(bw) / scale, float(bh) / scale
        corners = np.float32([
            [-bw_o / 2, -bh_o / 2], [bw_o / 2, -bh_o / 2],
            [bw_o / 2, bh_o / 2], [-bw_o / 2, bh_o / 2],
        ])
        rotation = np.float32([[cos, -sin], [sin, cos]])
        corners = corners @ rotation.T + np.float32([cx_o, cy_o])
        candidates.append({
            "confidence": float(conf),
            "center": (cx_o, cy_o),
            "wh": (bw_o, bh_o),
            "theta_deg": float(ang) * 180.0 / math.pi,
            "corners": corners,
            "class_id": cls_id,
        })
    candidates.sort(key=lambda c: -c["confidence"])
    finished = perf_counter()
    timings = {
        "preprocess": (prepared - started) * 1000,
        "forward": (inferred - prepared) * 1000,
        "postprocess": (finished - inferred) * 1000,
    }
    return candidates, timings


def _angle(cx: float, cy: float, x: float, y: float) -> float:
    return (math.degrees(math.atan2(x - cx, -(y - cy))) + 360.0) % 360.0


def _sector(angle: float) -> int:
    if angle >= 330.0 or angle < 90.0:
        return 1
    if angle < 210.0:
        return 2
    return 3


# ---------------------------------------------------------------- Top2（与v11一致）

def _draw_top2(image, cx, cy, radius, support, best, winner, ok, reason, timings, params):
    out = image.copy()
    if radius > 0:
        cv2.circle(out, (round(cx), round(cy)), round(radius), (0, 255, 255), 10, cv2.LINE_AA)
        cv2.drawMarker(out, (round(cx), round(cy)), (255, 0, 255), cv2.MARKER_CROSS, 80, 8)
    if best is not None:
        corners = np.round(best["corners"]).astype(np.int32)
        cv2.polylines(out, [corners.reshape(-1, 1, 2)], True, (0, 0, 255), 12, cv2.LINE_AA)
        x, y = best["center"]
        cv2.drawMarker(out, (round(x), round(y)), (0, 0, 255), cv2.MARKER_CROSS, 60, 8)
    from PIL import Image, ImageDraw, ImageFont
    pil = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
    painter = ImageDraw.Draw(pil)
    font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 42)
    status = "OK" if ok else "NG"
    winner_text = SECTOR_OUTPUT_CODES.get(winner, "未命中")
    lines = [
        f"OBB文字定位  判定：{status}  区域：{winner_text}  输出角度：{SECTOR_CENTERS.get(winner, '无')}°",
        reason,
        f"圆支持率：{support:.3f}   圆半径比例门控 {params['gate_min']:.4f}~{params['gate_max']:.4f}",
    ]
    if best is not None:
        lines.append(
            f"文字置信度：{best['confidence']:.3f}   文字中心径向比例：{best['radius_ratio']:.3f}   位置角：{best['position_angle']:.1f}°   长轴角：{best['theta_deg']:.1f}°"
        )
    shown_total = sum(timings[key] for key in ("image_decode", "circle_fit", "onnx_preprocess",
                                               "onnx_forward", "onnx_postprocess", "decision"))
    lines.append(
        "耗时ms  解码{:.0f} 圆拟合{:.0f} 预处理{:.0f} 前向{:.0f} 后处理{:.0f} 判定{:.0f} 总计{:.0f}".format(
            timings["image_decode"], timings["circle_fit"], timings["onnx_preprocess"],
            timings["onnx_forward"], timings["onnx_postprocess"], timings["decision"], shown_total)
    )
    for index, text in enumerate(lines):
        color = (255, 220, 0) if index else ((80, 255, 80) if ok else (90, 90, 255))
        painter.text((35, 145 + index * 58), text, font=font, fill=color,
                     stroke_width=3, stroke_fill=(0, 0, 0))
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def _process_top2(image_path, output, args):
    started = perf_counter()
    cv2.setNumThreads(max(1, min(4, os.cpu_count() or 1)))
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(image_path)
    decoded = perf_counter()
    cx, cy, radius, support = fit_inner_circle(image)
    circle_fitted = perf_counter()
    circle_ratio = radius / max(1, image.shape[1])
    gate_min = float(getattr(args, "algorithm2_circle_radius_ratio_min", 0.089))
    gate_max = float(getattr(args, "algorithm2_circle_radius_ratio_max", 0.095))
    params = {"gate_min": gate_min, "gate_max": gate_max}

    ok = False
    winner = None
    best = None
    all_candidates = []
    model_ms = {"preprocess": 0.0, "forward": 0.0, "postprocess": 0.0}
    reason = ""
    class_name = "NONE"

    if radius <= 0 or support < 0.80:
        reason = f"OBB算法内圆定位异常，支持率={support:.3f}"
        circle_valid = False
    elif not gate_min <= circle_ratio <= gate_max:
        class_name = "MIXED"
        reason = f"混料（内圆半径比例{circle_ratio:.4f}不在Top2允许范围{gate_min:.4f}~{gate_max:.4f}）"
        circle_valid = True
    else:
        circle_valid = True
        all_candidates, model_ms = _predict_obb(image, "top2")
        u_min = float(_load_params("top2")["text_center_radius_ratio_min"])
        u_max = float(_load_params("top2")["text_center_radius_ratio_max"])
        for candidate in all_candidates:
            x, y = candidate["center"]
            candidate["position_angle"] = _angle(cx, cy, x, y)
            candidate["radius_ratio"] = math.hypot(x - cx, y - cy) / max(radius, 1.0)
            candidate["sector"] = _sector(candidate["position_angle"])
        valid = [c for c in all_candidates if u_min <= c["radius_ratio"] <= u_max]
        if not valid:
            reason = "整图OBB未检出Top2文字（或文字位置超出允许径向范围）"
        else:
            best = valid[0]
            winner = best["sector"]
            ok = True
            class_name = "top2"
            reason = (
                f"OBB单次前向命中区域{SECTOR_OUTPUT_CODES[winner]}（中心{SECTOR_CENTERS[winner]}°），"
                f"置信度{best['confidence']:.3f}，位置角{best['position_angle']:.1f}°"
            )

    angle = SECTOR_CENTERS.get(winner, "")
    plc_angle = SECTOR_OUTPUT_CODES.get(winner, "")
    decided = perf_counter()
    timings = {
        "image_decode": round((decoded - started) * 1000, 1),
        "circle_fit": round((circle_fitted - decoded) * 1000, 1),
        "onnx_preprocess": round(model_ms["preprocess"], 1),
        "onnx_forward": round(model_ms["forward"], 1),
        "onnx_postprocess": round(model_ms["postprocess"], 1),
        "onnx_predict": round(sum(model_ms.values()), 1),
        "decision": round((decided - circle_fitted) * 1000 - sum(model_ms.values()), 1),
    }
    final = {
        "class_name": class_name,
        "result": "OK" if ok else "NG",
        "angle": angle,
        "plc_angle": plc_angle,
        "reason": reason,
        "circle_valid": circle_valid,
        "algorithm": "algorithm3_obb_text_localization",
        "final_sector": SECTOR_OUTPUT_CODES.get(winner),
        "physical_sector": winner,
        "final_sector_name": f"区域{SECTOR_OUTPUT_CODES.get(winner, '')}（中心{angle}°）" if winner else "未命中扇区",
        "final_sector_center_angle": angle,
        "obb_confidence": best["confidence"] if best else None,
        "obb_center_radius_ratio": best["radius_ratio"] if best else None,
        "obb_position_angle": best["position_angle"] if best else None,
        "obb_long_axis_angle": best["theta_deg"] if best else None,
        "obb_candidates": [
            {
                "confidence": round(c["confidence"], 4),
                "position_angle": round(c["position_angle"], 2),
                "radius_ratio": round(c["radius_ratio"], 4),
                "sector": SECTOR_OUTPUT_CODES[c["sector"]],
            }
            for c in all_candidates[:8]
        ],
        "obb_model": TOP2_MODEL.name,
        "obb_imgsz": int(_load_params("top2")["imgsz"]),
        "image": Path(image_path).name,
        "source": str(image_path),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "circle": {"cx": cx, "cy": cy, "radius": radius},
        "circle_support": support,
        "circle_radius_ratio": circle_ratio,
        "circle_radius_ratio_min": gate_min,
        "circle_radius_ratio_max": gate_max,
        "instance_count": len(all_candidates),
    }
    timings["overlay_save"] = 0.0
    rendered = _draw_top2(image, cx, cy, radius, support, best, winner, ok, reason, timings, params)
    output.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(output), rendered, [cv2.IMWRITE_JPEG_QUALITY, 92]):
        raise OSError(f"结果图保存失败：{output}")
    timings["overlay_save"] = round((perf_counter() - decided) * 1000, 1)
    timings["total"] = round((perf_counter() - started) * 1000, 1)
    final["timings_ms"] = timings
    return final


# ---------------------------------------------------------------- Top1（v12 新链路）

def _crop_keep_canvas(image: np.ndarray, cx, cy, radius, half_w_ratio, half_h_ratio):
    """以圆心为中心生成覆盖工件的矩形，矩形外补黑；保留原始画布尺度（同旧链路做法）。"""
    h, w = image.shape[:2]
    half_w = max(1, round(float(half_w_ratio) * radius))
    half_h = max(1, round(float(half_h_ratio) * radius))
    x1, y1 = round(cx) - half_w, round(cy) - half_h
    x2, y2 = round(cx) + half_w, round(cy) + half_h
    masked = np.zeros_like(image)
    sx1, sy1 = max(0, x1), max(0, y1)
    sx2, sy2 = min(w, x2 + 1), min(h, y2 + 1)
    if sx2 > sx1 and sy2 > sy1:
        masked[sy1:sy2, sx1:sx2] = image[sy1:sy2, sx1:sx2]
    return masked, (x1, y1, x2, y2)


def _draw_top1(image, cx, cy, radius, support, best, ok, reason, timings, params, rect):
    out = image.copy()
    if radius > 0:
        cv2.circle(out, (round(cx), round(cy)), round(radius), (0, 255, 255), 10, cv2.LINE_AA)
        cv2.drawMarker(out, (round(cx), round(cy)), (255, 0, 255), cv2.MARKER_CROSS, 80, 8)
    x1, y1, x2, y2 = rect
    cv2.rectangle(out, (max(0, x1), max(0, y1)), (min(out.shape[1] - 1, x2), min(out.shape[0] - 1, y2)),
                  (255, 120, 0), 6, cv2.LINE_AA)
    if best is not None:
        corners = np.round(best["corners"]).astype(np.int32)
        cv2.polylines(out, [corners.reshape(-1, 1, 2)], True, (0, 0, 255), 12, cv2.LINE_AA)
        x, y = best["center"]
        cv2.drawMarker(out, (round(x), round(y)), (0, 0, 255), cv2.MARKER_CROSS, 60, 8)
    from PIL import Image, ImageDraw, ImageFont
    pil = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
    painter = ImageDraw.Draw(pil)
    font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 42)
    status = "OK" if ok else "NG"
    cls_text = best["class_name"] if best is not None else "未检出"
    lines = [
        f"OBB四类识别  判定：{status}  类别：{cls_text}  输出角度：{'0°' if ok else '无'}",
        reason,
        f"圆支持率：{support:.3f}   圆半径比例门控 {params['gate_min']:.4f}~{params['gate_max']:.4f}",
    ]
    if best is not None:
        lines.append(
            f"字符置信度：{best['confidence']:.3f}   字符中心径向比例：{best['radius_ratio']:.3f}   长轴角：{best['theta_deg']:.1f}°"
        )
    shown_total = sum(timings[key] for key in ("image_decode", "circle_fit", "center_crop",
                                               "onnx_predict", "decision"))
    lines.append(
        "耗时ms  解码{:.0f} 圆拟合{:.0f} 裁图{:.0f} 前向{:.0f} 判定{:.0f} 总计{:.0f}".format(
            timings["image_decode"], timings["circle_fit"], timings["center_crop"],
            timings["onnx_predict"], timings["decision"], shown_total)
    )
    for index, text in enumerate(lines):
        color = (255, 220, 0) if index else ((80, 255, 80) if ok else (90, 90, 255))
        painter.text((35, 145 + index * 58), text, font=font, fill=color,
                     stroke_width=3, stroke_fill=(0, 0, 0))
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def _process_top1(image_path, output, args):
    started = perf_counter()
    cv2.setNumThreads(max(1, min(4, os.cpu_count() or 1)))
    params = _load_params("top1")
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(image_path)
    decoded = perf_counter()
    cx, cy, radius, support = fit_inner_circle(image)
    circle_fitted = perf_counter()
    circle_ratio = radius / max(1, image.shape[1])
    gate_min = float(getattr(args, "algorithm1_circle_radius_ratio_min", 0.095))
    gate_max = float(getattr(args, "algorithm1_circle_radius_ratio_max", 0.105))
    params["gate_min"], params["gate_max"] = gate_min, gate_max

    ok = False
    best = None
    all_candidates = []
    model_ms = {"preprocess": 0.0, "forward": 0.0, "postprocess": 0.0}
    reason = ""
    class_name = "NONE"
    angle = ""
    rect = (0, 0, image.shape[1] - 1, image.shape[0] - 1)

    if radius <= 0 or support < 0.80:
        reason = f"未检出目标（内圆拟合支持率不足：{support:.3f}）"
        circle_valid = False
    elif not gate_min <= circle_ratio <= gate_max:
        class_name = "MIXED"
        reason = f"混料（内圆半径比例{circle_ratio:.4f}不在Top1允许范围{gate_min:.4f}~{gate_max:.4f}）"
        circle_valid = True
    else:
        circle_valid = True
        masked, rect = _crop_keep_canvas(image, cx, cy, radius,
                                         params["rect_half_w_ratio"], params["rect_half_h_ratio"])
        cropped = perf_counter()
        all_candidates, model_ms = _predict_obb(masked, "top1")
        for candidate in all_candidates:
            x, y = candidate["center"]
            candidate["class_name"] = TOP1_CLASS_NAMES.get(candidate["class_id"], f"cls{candidate['class_id']}")
            candidate["radius_ratio"] = math.hypot(x - cx, y - cy) / max(radius, 1.0)
            candidate["delta_x"] = x - cx
        u_max = float(params.get("candidate_radius_ratio_max", 3.5))
        valid = [c for c in all_candidates if c["radius_ratio"] <= u_max]
        model_done = perf_counter()
        tolerance = float(getattr(args, "circle_tolerance_ratio", 0.02)) * radius
        if not valid:
            reason = "矩形裁图后未检出top1字符（含径向上限过滤）"
        else:
            best = valid[0]
            class_name = best["class_name"]
            if best["class_id"] != 3:
                reason = f"不是允许的top1小r（识别到{class_name}）"
            else:
                delta = best["delta_x"]
                if abs(delta) <= tolerance:
                    reason = f"中心落在竖直分界容差内 delta={delta:.1f}"
                elif delta < 0:
                    reason = f"限位孔位于圆心左侧，非正右方 delta={delta:.1f}"
                else:
                    ok = True
                    angle = 0
                    reason = f"限位孔位于圆心正右方 delta={delta:.1f}"
        decided = perf_counter()
        timings = {
            "image_decode": round((decoded - started) * 1000, 1),
            "circle_fit": round((circle_fitted - decoded) * 1000, 1),
            "center_crop": round((cropped - circle_fitted) * 1000, 1),
            "onnx_predict": round(sum(model_ms.values()), 1),
            "onnx_preprocess": round(model_ms["preprocess"], 1),
            "onnx_forward": round(model_ms["forward"], 1),
            "onnx_postprocess": round(model_ms["postprocess"], 1),
            "decision": round((decided - model_done) * 1000, 1),
        }
        final = {
            "class_name": class_name,
            "result": "OK" if ok else "NG",
            "angle": angle,
            "reason": reason,
            "circle_valid": circle_valid,
            "rule": "obb4_single_material",
            "circle_support": support,
            "image": Path(image_path).name,
            "source": str(image_path),
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "circle": {"cx": cx, "cy": cy, "radius": radius},
            "circle_radius_ratio": circle_ratio,
            "circle_radius_ratio_min": gate_min,
            "circle_radius_ratio_max": gate_max,
            "model_crop": {
                "x1": rect[0], "y1": rect[1], "x2": rect[2], "y2": rect[3],
                "half_w_ratio": params["rect_half_w_ratio"],
                "half_h_ratio": params["rect_half_h_ratio"],
                "mode": "circle_center_rect_black_fill",
            },
            "instance_count": len(all_candidates),
            "obb_confidence": best["confidence"] if best else None,
            "obb_center_radius_ratio": best["radius_ratio"] if best else None,
            "obb_long_axis_angle": best["theta_deg"] if best else None,
            "obb_model": TOP1_MODEL.name,
            "obb_imgsz": int(params["imgsz"]),
            "obb_candidates": [
                {
                    "class_name": c["class_name"],
                    "confidence": round(c["confidence"], 4),
                    "radius_ratio": round(c["radius_ratio"], 4),
                }
                for c in all_candidates[:8]
            ],
        }
        timings["overlay_save"] = 0.0
        rendered = _draw_top1(image, cx, cy, radius, support, best, ok, reason, timings, params, rect)
        output.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(output), rendered, [cv2.IMWRITE_JPEG_QUALITY, 92]):
            raise OSError(f"结果图保存失败：{output}")
        timings["overlay_save"] = round((perf_counter() - decided) * 1000, 1)
        timings["total"] = round((perf_counter() - started) * 1000, 1)
        final["timings_ms"] = timings
        return final

    # 圆门控未过的分支
    decided = perf_counter()
    timings = {
        "image_decode": round((decoded - started) * 1000, 1),
        "circle_fit": round((circle_fitted - decoded) * 1000, 1),
        "center_crop": 0.0,
        "onnx_predict": 0.0,
        "decision": round((decided - circle_fitted) * 1000, 1),
    }
    final = {
        "class_name": class_name,
        "result": "NG",
        "angle": "",
        "reason": reason,
        "circle_valid": circle_valid,
        "rule": "circle_gate",
        "circle_support": support,
        "image": Path(image_path).name,
        "source": str(image_path),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "circle": {"cx": cx, "cy": cy, "radius": radius},
        "circle_radius_ratio": circle_ratio,
        "circle_radius_ratio_min": gate_min,
        "circle_radius_ratio_max": gate_max,
        "instance_count": 0,
        "model_skipped": True,
    }
    timings["overlay_save"] = 0.0
    rendered = _draw_top1(image, cx, cy, radius, support, None, False, reason, timings, params, rect)
    output.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(output), rendered, [cv2.IMWRITE_JPEG_QUALITY, 92]):
        raise OSError(f"结果图保存失败：{output}")
    timings["overlay_save"] = round((perf_counter() - decided) * 1000, 1)
    timings["total"] = round((perf_counter() - started) * 1000, 1)
    final["timings_ms"] = timings
    return final


def process_one(model, image_path, output, args, recipe=0):
    if recipe == 2:
        return _process_top2(image_path, output, args)
    return _process_top1(image_path, output, args)
