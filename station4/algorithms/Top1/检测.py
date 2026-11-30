from __future__ import annotations

"""Top1面别门控、整环双黑区及中心连线角度；数值沿用已验证版本。"""
import importlib.util
from pathlib import Path
import cv2
import numpy as np

_text_spec = importlib.util.spec_from_file_location("station4_draw_text", Path(__file__).resolve().parents[1] / "绘字.py")
if _text_spec is None or _text_spec.loader is None:
    raise RuntimeError("无法加载工位4中文绘字模块")
_text_mod = importlib.util.module_from_spec(_text_spec)
_text_spec.loader.exec_module(_text_mod)

p = Path(__file__).resolve().with_name("圆心定位.py")
spec = importlib.util.spec_from_file_location("station4_top1_center", p)
center = importlib.util.module_from_spec(spec)
spec.loader.exec_module(center)
robust_edge_fit = center.robust_edge_fit


def face_type(gray, fit, threshold=88):
    angles = np.linspace(0, 2 * np.pi, 720, endpoint=False)
    radii = np.arange(260, 300, dtype=np.float32)
    x = (fit["center_x_px"] + np.cos(angles)[:, None] * radii).astype(np.float32)
    y = (fit["center_y_px"] + np.sin(angles)[:, None] * radii).astype(np.float32)
    polar = cv2.remap(gray, x, y, cv2.INTER_LINEAR)
    mean = float(polar.mean())
    return ("正面" if mean >= threshold else "反面"), mean


def annulus_mask(shape, fit, inner_ratio=4.10, outer_ratio=5.65):
    yy, xx = np.indices(shape, dtype=np.float32)
    rr = np.hypot(xx - fit["center_x_px"], yy - fit["center_y_px"])
    r0 = inner_ratio * float(fit["radius_px"])
    r1 = outer_ratio * float(fit["radius_px"])
    return (rr >= r0) & (rr <= r1), rr, r0, r1


def component_candidates(gray, fit, threshold, open_kernel=3):
    ring, rr, r0, r1 = annulus_mask(gray.shape, fit)
    sm = cv2.GaussianBlur(gray, (3, 3), 0)
    mask = ((sm < threshold) & ring).astype(np.uint8)
    if open_kernel > 1:
        el = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (open_kernel, open_kernel))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, el)
    n, labels, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    candidates = []
    cx, cy = fit["center_x_px"], fit["center_y_px"]
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < 50000:
            continue
        ys, xs = np.where(labels == i)
        if len(xs) == 0:
            continue
        mx, my = float(xs.mean()), float(ys.mean())
        angle = float(np.degrees(np.arctan2(my - cy, mx - cx)))
        radius = float(np.hypot(mx - cx, my - cy))
        candidates.append({"label": i, "area": area, "center": (mx, my), "angle": angle, "radius": radius})
    candidates.sort(key=lambda x: x["area"], reverse=True)
    return ring, mask, labels, candidates, (r0, r1)


def choose_pair(candidates, center):
    if len(candidates) < 2:
        return None, {"候选数": len(candidates), "评分": 0.0}
    cx, cy = center
    best = None
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            a, b = candidates[i], candidates[j]
            da = abs(((a["angle"] - b["angle"] + 180) % 360) - 180)
            sep = min(da, 360 - da)
            sep_score = max(0.0, 1.0 - abs(180.0 - sep) / 90.0)
            sym = min(a["area"], b["area"]) / max(a["area"], b["area"])
            radial = min(a["radius"], b["radius"]) / max(a["radius"], b["radius"])
            score = 0.45 * sep_score + 0.35 * sym + 0.20 * radial
            if best is None or score > best[0]:
                best = (score, a, b, sep, sym, radial)
    if best is None:
        return None, {"候选数": len(candidates), "评分": 0.0}
    _, a, b, sep, sym, radial = best
    return (a, b), {"候选数": len(candidates), "评分": best[0], "中心夹角差_deg": sep, "面积对称度": sym, "半径一致性": radial}


def masks_from_pair(labels, pair):
    if pair is None:
        return []
    return [(labels == pair[0]["label"]).astype(np.uint8), (labels == pair[1]["label"]).astype(np.uint8)]


def line_metrics(a, b, center):
    ax, ay = a; bx, by = b; cx, cy = center
    dx, dy = bx - ax, by - ay
    length = float(np.hypot(dx, dy))
    # 以正上方为0°，沿顺时针方向量白色中心线，线方向按180°周期归一化到0~180°。
    ray_x, ray_y = bx - cx, by - cy
    angle = float(np.degrees(np.arctan2(ray_x, -ray_y)) % 180.0) if length else float("nan")
    cross = abs(dx * (cy - ay) - dy * (cx - ax))
    dperp = cross / length if length else float("nan")
    error = float(np.degrees(np.arctan2(dperp, length / 2.0))) if length else float("nan")
    return {"偏转角_deg": angle, "角度定义": "正上方为0°、顺时针量白色中心线、范围0~180°", "中心偏置等效角误差_deg": error, "圆心到连线垂距_px": dperp, "两区中心连线长度_px": length}


def overlay(gray, fit, ring, comps, centers, metric, out, title):
    cx, cy = fit["center_x_px"], fit["center_y_px"]
    size = 1250; x0, y0 = int(cx - size), int(cy - size); x1, y1 = int(cx + size), int(cy + size)
    view = cv2.cvtColor(gray[y0:y1, x0:x1], cv2.COLOR_GRAY2BGR)
    def cs(m): return cv2.findContours(m[y0:y1, x0:x1].astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]
    cv2.drawContours(view, cs(ring.astype(np.uint8)), -1, (0, 255, 255), 3, cv2.LINE_AA)
    # 品红圆只表示圆心拟合基准：中央内部亮圆与黑孔交界的内缘；不使用外部白色壳体轮廓。
    cv2.circle(view, (int(cx - x0), int(cy - y0)), int(fit["radius_px"]), (255, 0, 255), 5, cv2.LINE_AA)
    for i, m in enumerate(comps):
        color = [(0, 255, 0), (255, 0, 0)][i]
        cv2.drawContours(view, cs(m), -1, color, 7, cv2.LINE_AA)
        p = centers[i]; cv2.drawMarker(view, (int(p[0] - x0), int(p[1] - y0)), color, cv2.MARKER_CROSS, 42, 4)
    if len(centers) == 2:
        p0, p1 = centers
        cv2.line(view, (int(p0[0] - x0), int(p0[1] - y0)), (int(p1[0] - x0), int(p1[1] - y0)), (255, 255, 255), 5, cv2.LINE_AA)
        cv2.drawMarker(view, (int(cx - x0), int(cy - y0)), (0, 255, 255), cv2.MARKER_CROSS, 50, 4)
        cv2.line(view, (int(cx - x0), int(cy - y0)), (int(cx - x0), 80), (0, 0, 255), 5, cv2.LINE_AA)
        angle = float(metric.get("偏转角_deg", float("nan")))
        if np.isfinite(angle):
            arc_radius = max(60, min(int(fit["radius_px"] * 0.82), 360))
            cv2.ellipse(view, (int(cx - x0), int(cy - y0)), (arc_radius, arc_radius), 0, -90, -90 + angle, (0, 255, 255), 8, cv2.LINE_AA)
    display_angle = float(metric.get('偏转角_deg', float('nan')))
    text = f"{title}  角度={display_angle:.3f}°  偏置误差={metric.get('中心偏置等效角误差_deg', float('nan')):.3f}°"
    view = _text_mod.draw_text_bgr(view, text, (25, 25), (0, 0, 255), 34, stroke=1, stroke_bgr=(0, 0, 0))
    view = _text_mod.draw_text_bgr(view, "品红内部亮圆内缘 | 黄色整环 | 绿蓝算法表层 | 白色中心连线 | 红色正上方0°参考线 | 黄色角弧", (25, 70), (255, 255, 255), 24, stroke=1, stroke_bgr=(0, 0, 0))
    cv2.imwrite(str(out), cv2.resize(view, None, fx=.65, fy=.65, interpolation=cv2.INTER_AREA))


def process_one(path, out_dir, threshold=88):
    gray = cv2.imread(str(path), 0)
    if gray is None or gray.size == 0:
        raise ValueError(f"Top1图像读取失败或为空：{path}")
    fit = robust_edge_fit(gray)
    face, mean = face_type(gray, fit, threshold)
    row = {"文件": str(path), "面别": face, "环带平均灰度": mean, "分类阈值": threshold, "判面环带内半径_px": 260, "判面环带外半径_px": 300, "圆心来源": "中央内部亮圆内缘", "内部亮圆半径_px": float(fit["radius_px"])}
    if face == "反面":
        view = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        center_xy = (round(fit["center_x_px"]), round(fit["center_y_px"]))
        cv2.circle(view, center_xy, 260, (255, 0, 255), 5, cv2.LINE_AA)
        cv2.circle(view, center_xy, 300, (255, 0, 255), 5, cv2.LINE_AA)
        view = cv2.resize(view, None, fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)
        view = _text_mod.draw_text_bgr(view, f"Top1 反面 | 环带均值 {mean:.2f} | 阈值 {threshold:g} | 不计算角度", (25, 25), (0, 0, 255), 32, stroke=1, stroke_bgr=(0, 0, 0))
        output = out_dir / (Path(path).stem + "_Top1_Back.png")
        cv2.imencode('.png', view)[1].tofile(str(output))
        row["叠加图"] = str(output)
        row.update({"角度阶段": "跳过", "备注": "反面门控通过后不进入角度检查"})
        return row
    trials = []
    for th in (35, 38, 40, 42, 45):
        # 5×5开运算去掉环带内细长粘连，同时保留历史黑区表层边界。
        ring, mask, labels, candidates, bounds = component_candidates(gray, fit, th, 5)
        pair, quality = choose_pair(candidates, (fit["center_x_px"], fit["center_y_px"]))
        quality.update({"阈值": th, "内半径_px": bounds[0], "外半径_px": bounds[1]})
        trials.append((quality.get("评分", 0.0), th, ring, labels, pair, quality))
    trials.sort(key=lambda x: x[0], reverse=True)
    _, th, ring, labels, pair, quality = trials[0]
    comps = masks_from_pair(labels, pair)
    centers = []
    for m in comps:
        ys, xs = np.where(m > 0); centers.append((float(xs.mean()), float(ys.mean())))
    center = (fit["center_x_px"], fit["center_y_px"])
    metric = line_metrics(centers[0], centers[1], center) if len(centers) == 2 else {}
    row.update({"角度阶段": "执行", "整环阈值": th, "内半径_px": quality.get("内半径_px"), "外半径_px": quality.get("外半径_px"), "两区数": len(comps), "两区面积_px": [int(x.sum()) for x in comps], "整环选区质量": quality, **metric})
    if len(comps) == 2:
        name = Path(path).stem + "_Top1_Rotation.png"
        overlay(gray, fit, ring, comps, centers, metric, out_dir / name, Path(path).stem)
        row["叠加图"] = str(out_dir / name)
    return row
