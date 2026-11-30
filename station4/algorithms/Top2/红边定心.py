from __future__ import annotations

"""Top2红色黑带内缘迭代定心及轮廓叠加。"""
import importlib.util
from pathlib import Path
import cv2
import numpy as np

_text_spec = importlib.util.spec_from_file_location("station4_draw_text_top2", Path(__file__).resolve().parents[1] / "绘字.py")
if _text_spec is None or _text_spec.loader is None:
    raise RuntimeError("无法加载工位4中文绘字模块")
_text_mod = importlib.util.module_from_spec(_text_spec)
_text_spec.loader.exec_module(_text_mod)

p = Path(__file__).resolve().with_name("径向拟合.py")
spec = importlib.util.spec_from_file_location("station4_top2_radial", p)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def read_gray(path: Path) -> np.ndarray:
    gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        raise RuntimeError(f"读取失败: {path}")
    return gray


def fit_score(q: dict[str, object]) -> float:
    fit = q.get("inner_fit")
    if not fit:
        return 1e9
    # 以残差为主，候选角度覆盖不足时加惩罚；不把外圆残差混入Top2目标边。
    return float(fit["p95"]) + 18.0 * max(0.0, 0.80 - float(fit["candidate_ratio"]))


def iterative_red_fit(gray: np.ndarray, seed: dict[str, float], max_iter: int = 3) -> tuple[dict[str, object], list[dict[str, object]]]:
    """红色黑带内缘拟合：初始圆心只作搜索中心，每轮拟合后回代圆心重搜。"""
    current = dict(seed)
    history: list[dict[str, object]] = []
    seed_center = np.array([seed["cx"], seed["cy"]], dtype=float)
    for iteration in range(max_iter):
        q = mod.profile_candidates(gray, current)
        q["迭代序号"] = iteration + 1
        q["搜索中心"] = [float(current["cx"]), float(current["cy"])]
        fit = q.get("inner_fit")
        if fit is None:
            history.append(q)
            break
        fitted_center = np.asarray(fit["center"], dtype=float)
        q["拟合中心偏移_px"] = float(np.linalg.norm(fitted_center - np.array([current["cx"], current["cy"]])))
        history.append(q)
        if q["拟合中心偏移_px"] <= 0.5:
            break
        # 只允许小步回代；极端跳变说明候选边可能被纹理吸走，不跟随坏点漂移。
        delta = fitted_center - np.array([current["cx"], current["cy"]])
        if float(np.linalg.norm(delta)) > 80.0:
            break
        current = dict(current)
        current["cx"], current["cy"] = float(fitted_center[0]), float(fitted_center[1])
    good = [q for q in history if q.get("inner_fit")]
    if not good:
        best = history[-1]
    else:
        best = min(good, key=fit_score)
    best["红边迭代次数"] = len(history)
    if best.get("inner_fit"):
        best["红边相对初始圆心偏移_px"] = float(
            np.linalg.norm(np.asarray(best["inner_fit"]["center"]) - seed_center)
        )
    else:
        best["红边相对初始圆心偏移_px"] = None
    return best, history


def draw_overlay(path: Path, label: str, seed: dict[str, float], q: dict[str, object], out_path: Path, stat_center=None, ring_bounds=None) -> None:
    gray = read_gray(path)
    vis = cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    vis = cv2.cvtColor(vis, cv2.COLOR_GRAY2BGR)
    if stat_center is not None and ring_bounds is not None:
        center = tuple(int(round(v * 0.5)) for v in stat_center)
        inner, outer = (int(round(v * 0.5)) for v in ring_bounds)
        mask = np.zeros(vis.shape[:2], dtype=np.uint8)
        cv2.circle(mask, center, outer, 255, -1)
        cv2.circle(mask, center, inner, 0, -1)
        tint = vis.copy()
        tint[mask > 0] = (180, 60, 255)
        vis = cv2.addWeighted(vis, 0.65, tint, 0.35, 0)
        cv2.circle(vis, center, inner, (180, 60, 255), 2, cv2.LINE_AA)
        cv2.circle(vis, center, outer, (180, 60, 255), 2, cv2.LINE_AA)
    c0 = (int(round(seed["cx"] * 0.5)), int(round(seed["cy"] * 0.5)))
    cv2.circle(vis, c0, int(round(seed["R"] * 0.5)), (0, 255, 255), 5, cv2.LINE_AA)
    fit = q.get("inner_fit")
    if fit:
        c = (int(round(fit["center"][0] * 0.5)), int(round(fit["center"][1] * 0.5)))
        cv2.circle(vis, c, int(round(fit["R"] * 0.5)), (0, 0, 255), 7, cv2.LINE_AA)
        pts = fit["points"]
        keep = fit["keep"]
        # profile_candidates 的点位于 0.25 缩小图；当前叠加图是 0.5 缩小图，
        # 必须放大 2 倍再绘制，避免候选点错误落到左上角。
        for p in pts[keep][::8]:
            cv2.circle(vis, (int(round(p[0] * 2.0)), int(round(p[1] * 2.0))), 2, (0, 0, 255), -1, cv2.LINE_AA)
        vis = _text_mod.draw_text_bgr(vis, f"R={fit['R']:.1f}px", (30, 30), (0, 0, 255), 34, stroke=1, stroke_bgr=(0, 0, 0))
    cv2.drawMarker(vis, c0, (255, 255, 255), cv2.MARKER_CROSS, 50, 3, cv2.LINE_AA)
    vis = _text_mod.draw_text_bgr(vis, "Top2 红边内缘", (30, 72), (0, 0, 255), 30, stroke=1, stroke_bgr=(0, 0, 0))
    cv2.imwrite(str(out_path), vis)

