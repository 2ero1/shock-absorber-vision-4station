from __future__ import annotations

"""Top2独立正反面环带判定；不检测Top1角度。"""
import importlib.util
from pathlib import Path
import cv2
import numpy as np


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def top2_fit_outer(gray: np.ndarray) -> tuple[float, float, float, float]:
    """Top2 独立外亮圆定心，仅服务于 Top2 环带统计和红边种子。"""
    small = cv2.resize(gray, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    h, w = small.shape
    blur = cv2.GaussianBlur(small, (0, 0), 2.0)
    circles = cv2.HoughCircles(blur, cv2.HOUGH_GRADIENT, dp=1.2, minDist=max(100, int(0.25 * min(h, w))), param1=100, param2=35, minRadius=max(120, int(0.16 * min(h, w))), maxRadius=int(0.38 * min(h, w)))
    hough_found = circles is not None
    if circles is None:
        cx0, cy0, r0 = w / 2.0, h / 2.0, 0.257 * min(h, w)
    else:
        c = circles[0].astype(float); center = np.array([w / 2.0, h / 2.0]); j = int(np.argmin(np.hypot(c[:, 0] - center[0], c[:, 1] - center[1]))); cx0, cy0, r0 = map(float, c[j])
    angles = np.linspace(0, 2 * np.pi, 720, endpoint=False)
    radii = np.arange(max(1, int(r0 - 35)), min(int(r0 + 100), int(max(h, w) * 0.75)) + 1)
    profile = []
    for r in radii:
        x = np.clip(np.rint(cx0 + r * np.cos(angles)).astype(int), 0, w - 1)
        y = np.clip(np.rint(cy0 + r * np.sin(angles)).astype(int), 0, h - 1)
        profile.append(small[y, x])
    profile = np.asarray(profile)
    # 只保留真正通过亮边候选的射线；半径值和角度必须一一对应。
    # 旧实现把缺失射线删掉后仍使用 angles[:len(vals)]，会把后面的半径
    # 错配到前面的角度，造成圆心跳到右下方（反面1最明显）。
    vals = []
    valid_angles = []
    for j in range(profile.shape[1]):
        z = profile[:, j] >= 180
        d = np.diff(np.r_[False, z, False].astype(np.int8)); starts = np.flatnonzero(d == 1); ends = np.flatnonzero(d == -1) - 1
        runs = [(radii[s], radii[e]) for s, e in zip(starts, ends) if 3 <= e - s + 1 <= 45]
        near = [q for q in runs if r0 + 10.0 <= q[1] <= r0 + 45.0]
        if near:
            vals.append(min(near, key=lambda q: abs(q[1] - (r0 + 15.0)))[1])
            valid_angles.append(angles[j])
    # 这套 Top2 样本的外亮圆直径随曝光会轻微漂移，半径采用经过8张离线图
    # 验证的几何先验 0.245×短边，再让圆心由整圈候选点修正；避免 Hough 抓到
    # 外壳反光时把正反判定环整体推大。
    radius = 0.245 * min(gray.shape)
    # 用射线候选点做一次线性圆拟合，允许工件中心相对画面中心有小偏移。
    pts = np.c_[cx0 + np.asarray(vals) * np.cos(np.asarray(valid_angles)), cy0 + np.asarray(vals) * np.sin(np.asarray(valid_angles))] if vals else np.empty((0, 2))
    # Hough 已找到外圆时，候选亮边往往只覆盖局部弧段；局部弧段拟合会
    # 把黄色初始圆心拉偏。因此黄色初始定位优先保持 Hough 圆心，只有
    # Hough 失败时才用有效射线圆拟合作为兜底。
    if len(pts) >= 40 and not hough_found:
        A = np.c_[2 * pts[:, 0], 2 * pts[:, 1], np.ones(len(pts))]; b = np.sum(pts * pts, axis=1); sol, *_ = np.linalg.lstsq(A, b, rcond=None); cx0, cy0 = float(sol[0]), float(sol[1]); radius = float(np.sqrt(max(0.0, sol[2] + cx0 * cx0 + cy0 * cy0)));
    # 上面的拟合只用于修正中心；半径回到原图尺度的稳定先验。
    return cx0 / 0.25, cy0 / 0.25, 0.245 * min(gray.shape), float(np.std(vals) / 0.25 if vals else 0.0)


def process(image: Path, out_dir: Path, pink_threshold: float = 65.5) -> dict:
    red_mod = load(Path(__file__).resolve().with_name("红边定心.py"), "station4_top2_red_algorithm")
    gray = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise RuntimeError(f"Top2图像读取失败：{image}")
    cx, cy, R, p95 = top2_fit_outer(gray)
    seed = {"cx": float(cx), "cy": float(cy), "R": float(R), "outer_p95": float(p95)}
    fit, history = red_mod.iterative_red_fit(gray, seed)
    inner_fit = fit.get("inner_fit") if isinstance(fit, dict) else None
    # 判面前先检查整圈边缘证据；局部背景也可能拟合出一个圆。
    coverage = float(inner_fit["candidate_ratio"]) if inner_fit else 0.0
    radius_ratio = float(inner_fit["R"] / R) if inner_fit else 0.0
    small = cv2.resize(gray, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    sy, sx = np.indices(small.shape)
    distance = np.hypot(sx - cx * 0.25, sy - cy * 0.25) / (R * 0.25)
    bright_ratio = float(np.mean(small[(distance >= 0.28) & (distance < 0.44)] > 180))
    wrong_type = coverage >= 0.30 and 0.80 <= radius_ratio <= 1.00 and bright_ratio < 0.55
    if coverage < 0.30 or not 0.80 <= radius_ratio <= 1.00 or wrong_type:
        overlay = out_dir / f"{image.stem}_Top2_NoValidPart.png"
        overlay.parent.mkdir(parents=True, exist_ok=True)
        vis = cv2.cvtColor(cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA), cv2.COLOR_GRAY2BGR)
        reason = "型号不匹配或特征不足，禁止判面" if wrong_type else "未检测到有效工件，禁止判面"
        vis = red_mod._text_mod.draw_text_bgr(vis, reason, (30, 30), (0, 0, 255), 36, stroke=1, stroke_bgr=(0, 0, 0))
        cv2.imwrite(str(overlay), vis)
        return {"嵌体类型": "Top2", "面别": "未识别", "偏转角度_deg": None,
                "中心偏置等效角误差_deg": None, "流程": reason,
                "算法": "Top2工件边缘有效性检查", "叠加图": str(overlay),
                "原始": {"文件名": image.name, "边缘候选角度比例": coverage,
                         "边缘半径比例": radius_ratio, "最低角度覆盖比例": 0.30,
                         "型号亮环比例": bright_ratio, "型号亮环最低比例": 0.55}}
    stat_center = inner_fit.get("center") if isinstance(inner_fit, dict) and inner_fit.get("center") is not None else [cx, cy]
    stat_cx, stat_cy = float(stat_center[0]), float(stat_center[1])
    yy, xx = np.indices(gray.shape, dtype=np.float32); rr = np.hypot(xx - stat_cx, yy - stat_cy)
    # 粉色环是用户确认的面别特征区；统计圆心使用红边拟合圆心，
    # 避免初始外圆圆心偏移把环带取到相邻结构上。蓝色环只作记录。
    pink = gray[(rr >= 0.589 * R) & (rr <= 0.640 * R)].astype(np.float32)
    blue = gray[(rr >= 0.535 * R) & (rr <= 0.589 * R)].astype(np.float32)
    contrast = float(pink.mean() - blue.mean())
    row = {"文件名": image.name, "圆心_x_px": stat_cx, "圆心_y_px": stat_cy, "初始圆心_x_px": cx, "初始圆心_y_px": cy, "统计圆心来源": "红边拟合圆心" if inner_fit else "外圆初始圆心", "统计圆心偏移_px": float(np.hypot(stat_cx-cx, stat_cy-cy)), "外圆半径_px": R, "圆拟合残差_p95_px": p95, "旧粉色参考环颜色": "粉色", "旧粉色参考环均值": float(pink.mean()), "旧粉色参考环中位数": float(np.median(pink)), "旧粉色参考环暗像素比例_lt80": float(np.mean(pink < 80.0)), "旧内侧参考环颜色": "蓝色（仅记录）", "旧内侧参考环均值": float(blue.mean()), "旧参考环亮度差": contrast}
    # 以用户最新确认的9张真值为生产基准：粉色环平均灰度较大为正面。
    # 当前9张的正反组间空档最大，阈值取两组边界中点约65.5灰度。
    angles = np.linspace(0, 2*np.pi, 720, endpoint=False, dtype=np.float32)
    radii = np.concatenate([np.linspace(.58,.60,30,endpoint=False), np.linspace(.67,.69,30,endpoint=False)]).astype(np.float32)
    mx = (stat_cx + R * radii[:,None] * np.cos(angles)).astype(np.float32)
    my = (stat_cy + R * radii[:,None] * np.sin(angles)).astype(np.float32)
    samples = cv2.remap(gray, mx, my, cv2.INTER_LINEAR)
    inner = float(np.median(samples[:30], axis=1).mean())
    outer = float(np.median(samples[30:], axis=1).mean())
    score = inner - outer
    row.update({"过渡内环灰度": inner, "过渡外环灰度": outer, "过渡灰度差": score})
    face = "正面" if score > pink_threshold else "反面" if score < -pink_threshold else "未识别"
    overlay = out_dir / f"{image.stem}_Top2_RedEdge.png"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    row.update({"面别判定阈值": pink_threshold, "面别规则": f"过渡灰度差>{pink_threshold:g}判正面，<-{pink_threshold:g}判反面，其余未识别"})
    red_mod.draw_overlay(image, "Top2实时", seed, fit, overlay)
    vis = cv2.imdecode(np.fromfile(str(overlay), dtype=np.uint8), cv2.IMREAD_COLOR)
    center = (round(stat_cx * 0.5), round(stat_cy * 0.5))
    for r, color in [(0.58, (255, 255, 0)), (0.60, (255, 255, 0)), (0.67, (0, 180, 255)), (0.69, (0, 180, 255))]:
        cv2.circle(vis, center, round(r * R * 0.5), color, 3, cv2.LINE_AA)
    vis = red_mod._text_mod.draw_text_bgr(vis, f"青色内环 {inner:.1f}  橙色外环 {outer:.1f}  过渡差 {score:.1f}", (30, 115), (255, 255, 255), 30, stroke=1, stroke_bgr=(0, 0, 0))
    vis = red_mod._text_mod.draw_text_bgr(vis, f"面别 {face}  判定阈值 ±{pink_threshold:g}", (30, 155), (255, 255, 255), 30, stroke=1, stroke_bgr=(0, 0, 0))
    cv2.imencode('.png', vis)[1].tofile(str(overlay))
    history_summary = [{"迭代序号": q.get("迭代序号"), "拟合中心": q.get("inner_fit", {}).get("center") if isinstance(q.get("inner_fit"), dict) else None, "拟合半径_px": q.get("inner_fit", {}).get("R") if isinstance(q.get("inner_fit"), dict) else None, "候选角度比例": q.get("inner_fit", {}).get("candidate_ratio") if isinstance(q.get("inner_fit"), dict) else None, "拟合中心偏移_px": q.get("拟合中心偏移_px")} for q in history]
    return {"嵌体类型": "Top2", "面别": face, "偏转角度_deg": None, "中心偏置等效角误差_deg": None, "流程": "Top2只判正反面，不输出Top1角度", "算法": "Top2内外环明暗过渡判面+红色黑带内缘迭代定心", "叠加图": str(overlay), "原始": {**row, "红边迭代次数": fit.get("红边迭代次数"), "红边相对初始圆心偏移_px": fit.get("红边相对初始圆心偏移_px"), "拟合历史": history_summary}}

