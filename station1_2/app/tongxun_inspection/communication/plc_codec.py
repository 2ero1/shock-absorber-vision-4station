from __future__ import annotations

from dataclasses import dataclass
import math

from ..models import AlgorithmOutcome


@dataclass(frozen=True)
class PlcInspectionResult:
    station: str
    ok: bool
    request_id: int | None = None
    reason: str = ""
    angle_deg: float | None = None


PLC_ANGLE_PERIOD_DEG = 60.0
PLC_ANGLE_SCALE = 100


def normalize_station2_plc_angle_deg(value: object) -> float:
    try:
        angle = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"工位二角度不是有效数值：{value!r}") from exc
    if not math.isfinite(angle):
        raise ValueError(f"工位二角度不是有限数值：{value!r}")
    return angle % PLC_ANGLE_PERIOD_DEG


def encode_station2_plc_angle_word(angle_deg: float) -> int:
    normalized = normalize_station2_plc_angle_deg(angle_deg)
    return int(round(normalized * PLC_ANGLE_SCALE)) % int(
        PLC_ANGLE_PERIOD_DEG * PLC_ANGLE_SCALE
    )


def _station2_angle_source(algorithm: str, metadata: dict) -> object:
    field = "periodic_error_deg" if algorithm == "config1" else "period_delta_angle_deg"
    return metadata.get(field)


def build_plc_result(
    station: str,
    algorithm: str | None,
    outcome: AlgorithmOutcome,
) -> PlcInspectionResult:
    reason = str(outcome.error or "")
    hole_detection = outcome.metadata.get("hole_detection")
    if not reason and isinstance(hole_detection, dict):
        reason = str(hole_detection.get("reason") or "")
    if station == "S1":
        return PlcInspectionResult("S1", bool(outcome.ok), reason=reason)
    if station != "S2" or algorithm not in {"config1", "config2"}:
        raise ValueError(f"unsupported PLC result source: station={station}, algorithm={algorithm}")
    if not outcome.ok:
        return PlcInspectionResult(station, False, reason=reason)
    raw_angle = _station2_angle_source(algorithm, outcome.metadata)
    try:
        angle_deg = normalize_station2_plc_angle_deg(raw_angle)
    except ValueError as exc:
        detail = str(exc)
        failure_reason = f"工位二检测结果缺少有效角度：{detail}"
        return PlcInspectionResult(station, False, reason=failure_reason)
    return PlcInspectionResult(station, True, reason=reason, angle_deg=angle_deg)
