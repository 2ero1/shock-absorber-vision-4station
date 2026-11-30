from __future__ import annotations

import queue
import socket
import shutil
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .acquisition import CameraDisconnectedError, CameraOpenError, FtpIntake, MvsCamera
from .communication import PlcInspectionResult, ScmvsTcpTrigger, build_plc_result
from .config import load_runtime_config, resolve_release_path, save_runtime_config
from .models import InspectionTask
from .observability import has_required_free_space
from .output import finalize_source, publish_debug, publish_intermediate_images
from .pipeline import Station1Algorithm, Station2Algorithm
from .tasking import create_task_id


_MAX_CAMERA_RECONNECT_BACKOFF_SECONDS = 30.0


def _camera_reconnect_backoff_ms(config: Any, attempt: int) -> int:
    """Return a bounded retry delay so a failed handle is not hot-looped."""
    base_seconds = max(float(config.station1.reconnect_interval_ms) / 1000.0, 0.0)
    if base_seconds <= 0.0:
        # Keep zero-delay configs useful in deterministic tests and for an
        # explicit operator reconnect; production config is 2000 ms.
        return 0
    exponent = min(max(int(attempt) - 1, 0), 10)
    delay = min(base_seconds * (2**exponent), _MAX_CAMERA_RECONNECT_BACKOFF_SECONDS)
    return int(round(delay * 1000.0))


class Station1Gate:
    def __init__(self) -> None:
        self.busy = False

    def begin(self) -> bool:
        if self.busy:
            return False
        self.busy = True
        return True

    def end(self) -> None:
        self.busy = False


class Station2State:
    def __init__(self, algorithm: str) -> None:
        self._algorithm = "config1"
        self.set_algorithm(algorithm)

    def set_algorithm(self, algorithm: str) -> None:
        if algorithm not in {"config1", "config2"}:
            raise ValueError("两工位产品类型只允许config1或config2")
        self._algorithm = algorithm

    def snapshot_algorithm(self) -> str:
        return self._algorithm


@dataclass
class PendingStation2Request:
    request_id: int | None
    deadline: float
    algorithm: str


def _emit(event_queue: Any, station: str, event_type: str, **data: Any) -> None:
    event_queue.put(
        {
            "station": station,
            "type": event_type,
            "time": datetime.now().isoformat(timespec="milliseconds"),
            **data,
        }
    )


def _offer_plc_result(
    plc_result_queue: Any | None,
    event_queue: Any,
    result: PlcInspectionResult,
) -> None:
    if plc_result_queue is None:
        return
    try:
        plc_result_queue.put_nowait(result)
    except queue.Full:
        event_queue.put(
            {
                "station": result.station,
                "type": "PLC_QUEUE_FULL",
                "reason": "PLC结果队列已满，检测结果无法发送",
            }
        )


def _picture_root(config: Any) -> Path:
    return config.station2.incoming_dir.parent.parent


def _correlate_result(
    result: PlcInspectionResult,
    request_id: int,
) -> PlcInspectionResult:
    return PlcInspectionResult(
        result.station,
        result.ok,
        request_id,
        result.reason,
        result.angle_deg,
    )


def _command_request_id(command: dict[str, Any]) -> int | None:
    request_id = command.get("request_id")
    if command.get("source") != "plc" or not isinstance(request_id, int):
        return None
    return request_id


def _command_algorithm(command: dict[str, Any], current: str) -> str:
    value = command.get("algorithm")
    if value is None:
        return current
    algorithm = str(value)
    if algorithm not in {"config1", "config2"}:
        raise ValueError("触发命令配方只允许config1或config2")
    return algorithm


def _elapsed_ms(started_at: float) -> float:
    return round((time.monotonic() - started_at) * 1000, 1)


def _exception_reason(stage: str, exc: Exception) -> str:
    detail = str(exc).strip() or "异常对象未提供消息"
    return f"{stage}：{type(exc).__name__}：{detail}"


def _configure_opencv_threads(thread_count: int) -> int:
    """Set the process-wide OpenCV pool before frame workers are created."""
    import cv2

    cv2.setNumThreads(thread_count)
    return int(cv2.getNumThreads())


def _reject_for_low_disk_space(
    config: Any,
    event_queue: Any,
    station: str,
    plc_result_queue: Any | None,
    request_id: int | None,
) -> bool:
    if has_required_free_space(
        config.output_root,
        config.debug.min_free_space_mb,
    ):
        return False
    _emit(
        event_queue,
        station,
        "DISK_SPACE_LOW",
        minimum_mb=config.debug.min_free_space_mb,
        request_id=request_id,
        reason=f"磁盘可用空间不足，要求至少保留{config.debug.min_free_space_mb}MB",
    )
    if request_id is not None:
        _offer_plc_result(
            plc_result_queue,
            event_queue,
            PlcInspectionResult(station, False, request_id, "磁盘可用空间不足"),
        )
    return True


def _process_station1_trigger(
    camera: MvsCamera,
    adapter: Station1Algorithm,
    config: Any,
    event_queue: Any,
    plc_result_queue: Any | None = None,
    request_id: int | None = None,
    algorithm: str = "config1",
    plc_dispatched_at: float | None = None,
) -> None:
    task_id = create_task_id("S1")
    created_at = datetime.now()
    started_at = time.monotonic()
    picture_root = _picture_root(config)
    processing_dir = picture_root / "station1" / "processing"
    error_dir = picture_root / "station1" / "error" / created_at.strftime("%Y-%m-%d")
    archive_dir = picture_root / "station1" / "source" / created_at.strftime("%Y-%m-%d")
    archive_dir.mkdir(parents=True, exist_ok=True)
    error_dir.mkdir(parents=True, exist_ok=True)
    frame_count = config.station1.multi_shot_count
    image_paths = [
        processing_dir / f"{task_id}_{frame_index:02d}.bmp"
        for frame_index in range(1, frame_count + 1)
    ]
    task_dir = Path(tempfile.mkdtemp(prefix=f"{task_id}_"))
    task = InspectionTask(task_id, "S1", image_paths[0], created_at, algorithm)
    success = False
    plc_result = PlcInspectionResult("S1", False, request_id, "工位一任务未完成")
    timings_ms: dict[str, Any] = {
        "capture_frames": [],
        "algorithm_frames": [],
    }
    execution: dict[str, int] = {}
    if plc_dispatched_at is not None:
        timings_ms["plc_queue_wait"] = _elapsed_ms(plc_dispatched_at)
    try:
        _emit(
            event_queue,
            "S1",
            "PROCESSING",
            task_id=task_id,
            algorithm=algorithm,
            request_id=request_id,
            frame_count=frame_count,
        )
        captured_paths: list[tuple[int, Path]] = []
        capture_started_at = time.monotonic()
        for frame_index, image_path in enumerate(image_paths, 1):
            frame_started_at = time.monotonic()
            try:
                camera.trigger_and_save_bmp(image_path, config.station1.frame_timeout_ms)
                captured_paths.append((frame_index, image_path))
                timings_ms["capture_frames"].append(
                    {"frame_index": frame_index, "elapsed_ms": _elapsed_ms(frame_started_at)}
                )
            except Exception as exc:
                timings_ms["capture_frames"].append(
                    {
                        "frame_index": frame_index,
                        "elapsed_ms": _elapsed_ms(frame_started_at),
                        "error": str(exc),
                    }
                )
                if isinstance(exc, CameraDisconnectedError):
                    raise
            if frame_index < frame_count and config.station1.multi_shot_interval_ms:
                time.sleep(config.station1.multi_shot_interval_ms / 1000.0)
        timings_ms["capture_total"] = _elapsed_ms(capture_started_at)
        if not captured_paths:
            failures = [
                f"第{item['frame_index']}张：{item['error']}"
                for item in timings_ms["capture_frames"]
                if item.get("error")
            ]
            detail = "；".join(failures) or "相机未返回图片且未提供错误消息"
            raise RuntimeError(f"连拍未获取到任何图片：{detail}")

        algorithm_started_at = time.monotonic()

        def process_frame(
            frame_index: int,
            image_path: Path,
        ) -> tuple[int, Path, Any | None, float, str | None]:
            frame_started_at = time.monotonic()
            frame_adapter = adapter.new_instance() if hasattr(adapter, "new_instance") else adapter
            try:
                outcome = frame_adapter.process_one(
                    image_path,
                    task_dir / f"frame_{frame_index:02d}",
                    algorithm,
                )
                return frame_index, image_path, outcome, _elapsed_ms(frame_started_at), None
            except Exception as exc:
                return frame_index, image_path, None, _elapsed_ms(frame_started_at), str(exc)

        def frame_timing(result: tuple[int, Path, Any | None, float, str | None]) -> dict[str, Any]:
            frame_index, _image_path, outcome, elapsed_ms, error = result
            if outcome is None:
                return {"frame_index": frame_index, "elapsed_ms": elapsed_ms, "error": error}
            timing = {"frame_index": frame_index, "elapsed_ms": elapsed_ms, "ok": outcome.ok}
            detail_timings = outcome.metadata.get("timings_ms")
            if isinstance(detail_timings, dict):
                timing["detail_timings_ms"] = detail_timings
            return timing

        frame_results: list[tuple[int, Path, Any]] = []
        worker_count = min(
            frame_count,
            len(captured_paths),
            config.station1.algorithm_max_workers,
        )
        execution = {
            "algorithm_workers": worker_count,
            "opencv_num_threads": _configure_opencv_threads(
                config.station1.opencv_num_threads
            ),
        }
        if worker_count == 1:
            for frame_index, image_path in captured_paths:
                result = process_frame(frame_index, image_path)
                if result[2] is not None:
                    frame_results.append(result[:3])
                timings_ms["algorithm_frames"].append(frame_timing(result))
                if result[2] is not None and build_plc_result("S1", None, result[2]).ok:
                    break
        else:
            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="station1-frame") as executor:
                futures = {
                    executor.submit(process_frame, frame_index, image_path): (frame_index, image_path)
                    for frame_index, image_path in captured_paths
                }
                for future in as_completed(futures):
                    frame_index, _image_path = futures[future]
                    result = future.result()
                    if result[2] is not None:
                        frame_results.append(result[:3])
                    timings_ms["algorithm_frames"].append(frame_timing(result))
        timings_ms["algorithm_parallel_total"] = _elapsed_ms(algorithm_started_at)
        execution["processed_algorithm_frames"] = len(frame_results)
        execution["skipped_algorithm_frames"] = len(captured_paths) - len(
            timings_ms["algorithm_frames"]
        )
        if not frame_results:
            failures = [
                f"第{item['frame_index']}张：{item['error']}"
                for item in timings_ms["algorithm_frames"]
                if item.get("error")
            ]
            detail = "；".join(failures) or "未返回可用结果"
            raise RuntimeError(f"连拍图片算法均执行失败：{detail}")

        selection_started_at = time.monotonic()
        result_candidates = [
            (*result, build_plc_result("S1", None, result[2]))
            for result in frame_results
        ]
        valid_results = [result for result in result_candidates if result[3].ok]
        selected_frame_index, selected_image_path, outcome, outcome_result = min(
            valid_results or result_candidates,
            key=lambda result: result[0],
        )
        task = InspectionTask(task_id, "S1", selected_image_path, created_at, algorithm)
        timings_ms["result_selection"] = _elapsed_ms(selection_started_at)
        timings_ms["total_before_publish"] = _elapsed_ms(started_at)
        if request_id is not None:
            plc_result = _correlate_result(outcome_result, request_id)
        publish_started_at = time.monotonic()
        debug_path = publish_debug(outcome, task, config.output_root)
        timings_ms["debug_publish"] = _elapsed_ms(publish_started_at)
        if config.debug.save_intermediate_images:
            intermediate_started_at = time.monotonic()
            publish_intermediate_images(task_dir, outcome.debug_path, task, config.output_root)
            timings_ms["intermediate_publish"] = _elapsed_ms(intermediate_started_at)
        timings_ms["total_to_result"] = _elapsed_ms(started_at)
        success = bool(outcome.ok)
        hole_detection = outcome.metadata.get("hole_detection")
        if not isinstance(hole_detection, dict):
            hole_detection = {}
        reason = str(
            outcome.error
            or hole_detection.get("reason")
            or ("检测通过" if outcome.ok else "检测未通过但算法未提供原因")
        )
        _emit(
            event_queue,
            "S1",
            "RESULT",
            task_id=task_id,
            algorithm=algorithm,
            ok=outcome.ok,
            debug_path=str(debug_path),
            error=outcome.error,
            reason=reason,
            hole_model=hole_detection.get("project"),
            hole_counts=hole_detection.get("counts"),
            hole_expected_counts=hole_detection.get("expected_counts"),
            hole_detection_status=hole_detection.get("status"),
            hole_inference_timings_ms=hole_detection.get("timings_ms"),
            request_id=request_id,
            frame_count=frame_count,
            selected_frame_index=selected_frame_index,
            timings_ms=timings_ms,
            execution=execution,
        )
    except Exception as exc:
        plc_result = PlcInspectionResult("S1", False, request_id, str(exc))
        timings_ms["total_before_publish"] = _elapsed_ms(started_at)
        reason = _exception_reason("工位一任务处理失败", exc)
        _emit(
            event_queue,
            "S1",
            "ERROR",
            task_id=task_id,
            error=str(exc),
            reason=reason,
            traceback=traceback.format_exc(),
            request_id=request_id,
            frame_count=frame_count,
            timings_ms=timings_ms,
        )
        _emit(
            event_queue,
            "S1",
            "RESULT",
            task_id=task_id,
            algorithm=algorithm,
            ok=False,
            debug_path=None,
            error=str(exc),
            reason=reason,
            hole_model=None,
            hole_counts=None,
            hole_expected_counts=None,
            hole_detection_status="ERROR",
            hole_inference_timings_ms=None,
            request_id=request_id,
            frame_count=frame_count,
            selected_frame_index=None,
            timings_ms=timings_ms,
            execution=execution,
            terminal_error=True,
        )
        if isinstance(exc, CameraDisconnectedError):
            raise
    finally:
        if request_id is not None:
            publish_result_started_at = time.monotonic()
            _offer_plc_result(plc_result_queue, event_queue, plc_result)
            _emit(
                event_queue,
                "S1",
                "PLC_RESULT_QUEUED",
                task_id=task_id,
                request_id=request_id,
                elapsed_ms=_elapsed_ms(publish_result_started_at),
                total_to_queue_ms=_elapsed_ms(started_at),
            )
        for image_path in image_paths:
            finalize_source(image_path, success, config.station1.keep_source_image, archive_dir, error_dir)
        shutil.rmtree(task_dir, ignore_errors=True)


def station1_worker(
    command_queue: Any,
    event_queue: Any,
    config_path: str,
    plc_result_queue: Any | None = None,
) -> None:
    config = load_runtime_config(config_path)
    runtime_path = Path(config_path)
    station1_root = resolve_release_path(runtime_path, config.station1.algorithm_root)
    mvs_import_dir = resolve_release_path(runtime_path, config.station1.mvs_import_dir)
    top1_package = resolve_release_path(
        runtime_path, config.station1.top1_model_package
    )
    top2_package = resolve_release_path(
        runtime_path, config.station1.top2_model_package
    )
    try:
        adapter = Station1Algorithm.from_script(
            station1_root / "station1_cover_classifier_router.py",
            top1_package,
            top2_package,
        )
    except Exception as exc:
        reason = _exception_reason("工位一孔洞模型初始化失败", exc)
        _emit(
            event_queue,
            "S1",
            "ERROR",
            error=f"工位一孔洞模型初始化失败：{exc}",
            reason=reason,
            traceback=traceback.format_exc(),
        )
        _emit(event_queue, "S1", "STOPPED")
        return
    algorithm = config.station2.algorithm
    camera: MvsCamera | None = None
    gate = Station1Gate()
    next_connect_at = 0.0
    reconnect_attempt = 0
    outage_started_at: float | None = None
    has_connected = False
    running = True
    _emit(event_queue, "S1", "STARTED", algorithm=algorithm)
    while running:
        if camera is None and config.station1.camera_serial:
            now = time.monotonic()
            if now >= next_connect_at:
                reconnect_attempt += 1
                # Prevent a second connection attempt before this attempt has
                # finished.  Failure below schedules the next retry.
                next_connect_at = float("inf")
                recovery_phase = "运行中断线恢复" if has_connected else "启动连接"
                _emit(
                    event_queue,
                    "S1",
                    "RECONNECTING",
                    attempt=reconnect_attempt,
                    recovery_phase=recovery_phase,
                    current_stage=f"{recovery_phase}：正在进行第{reconnect_attempt}次连接",
                    reason=(
                        "正在重新枚举相机、创建新句柄并恢复取流"
                        if has_connected
                        else "正在等待相机完成上电和网络初始化"
                    ),
                )
                candidate = MvsCamera(mvs_import_dir=mvs_import_dir)
                try:
                    device = candidate.connect(
                        config.station1.camera_serial,
                        config.station1.trigger_source,
                        config.station1.exposure_time_us,
                        config.station1.gain,
                    )
                    camera = candidate
                    if has_connected:
                        recovered_at = time.monotonic()
                        _emit(
                            event_queue,
                            "S1",
                            "CAMERA_RECONNECTED",
                            attempt=reconnect_attempt,
                            outage_duration_ms=round(
                                (recovered_at - (outage_started_at or recovered_at))
                                * 1000,
                                1,
                            ),
                            serial=device.serial,
                            model=device.model,
                            ip=device.ip,
                            current_stage="相机已重新连接并恢复取流，正在恢复READY",
                            reason="旧句柄已释放，新句柄已创建，取流已启动",
                        )
                    has_connected = True
                    reconnect_attempt = 0
                    next_connect_at = 0.0
                    outage_started_at = None
                    _emit(
                        event_queue,
                        "S1",
                        "READY",
                        serial=device.serial,
                        model=device.model,
                        ip=device.ip,
                        current_stage="相机、采集和算法链路已就绪，等待触发",
                    )
                except Exception as exc:
                    close_error = ""
                    try:
                        candidate.close()
                    except Exception as close_exc:
                        close_error = str(close_exc)
                    if outage_started_at is None:
                        outage_started_at = now
                    backoff_ms = _camera_reconnect_backoff_ms(config, reconnect_attempt)
                    next_connect_at = time.monotonic() + backoff_ms / 1000.0
                    error_code = getattr(exc, "error_code", None)
                    error_code_text = (
                        f"0x{int(error_code) & 0xFFFFFFFF:08x}"
                        if isinstance(error_code, int)
                        else None
                    )
                    if isinstance(exc, CameraOpenError) and error_code_text == "0x80000203":
                        reason = (
                            "MVS打开相机返回0x80000203；当前按设备仍被占用或SDK尚未完成释放处理，"
                            "本次候选句柄已清理，稍后按退避策略重试"
                        )
                    else:
                        reason = _exception_reason("工位一相机连接失败", exc)
                    _emit(
                        event_queue,
                        "S1",
                        "DISCONNECTED",
                        error=str(exc),
                        error_code=error_code_text,
                        attempt=reconnect_attempt,
                        recovery_phase=recovery_phase,
                        backoff_ms=backoff_ms,
                        next_retry_in_ms=backoff_ms,
                        close_error=close_error or None,
                        current_stage=f"{recovery_phase}失败，等待自动重试",
                        reason=(
                            reason
                            + (
                                "；旧句柄释放也报告异常，请检查MVS进程是否仍占用"
                                if close_error
                                else ""
                            )
                        ),
                    )
        elif camera is None and not config.station1.camera_serial:
            _emit(event_queue, "S1", "UNBOUND", error="请现场填写工位一相机序列号")
            time.sleep(0.5)
        try:
            command = command_queue.get(timeout=0.1)
        except queue.Empty:
            continue
        command_type = command.get("type")
        if command_type == "stop":
            running = False
        elif command_type == "set_algorithm":
            algorithm = str(command.get("value"))
            if algorithm not in {"config1", "config2"}:
                raise ValueError("两工位产品类型只允许config1或config2")
            _emit(event_queue, "S1", "ALGORITHM_CHANGED", algorithm=algorithm)
        elif command_type == "reload_config":
            config = load_runtime_config(config_path)
            algorithm = config.station2.algorithm
        elif command_type == "reconnect":
            if camera is not None:
                camera.close()
                camera = None
            config = load_runtime_config(config_path)
            reconnect_attempt = 0
            next_connect_at = 0.0
        elif command_type == "trigger":
            request_id = _command_request_id(command)
            trigger_algorithm = _command_algorithm(command, algorithm)
            if _reject_for_low_disk_space(
                config,
                event_queue,
                "S1",
                plc_result_queue,
                request_id,
            ):
                continue
            if camera is None:
                _emit(
                    event_queue,
                    "S1",
                    "ERROR",
                    error="相机未就绪，触发被拒绝",
                    request_id=request_id,
                )
                if request_id is not None:
                    _offer_plc_result(
                        plc_result_queue,
                        event_queue,
                        PlcInspectionResult("S1", False, request_id, "相机未就绪，触发被拒绝"),
                    )
            elif not gate.begin():
                _emit(
                    event_queue,
                    "S1",
                    "BUSY_TRIGGER_REJECTED",
                    request_id=request_id,
                    reason="工位一正在处理上一任务，本次触发被拒绝",
                )
                if request_id is not None:
                    _offer_plc_result(
                        plc_result_queue,
                        event_queue,
                        PlcInspectionResult("S1", False, request_id, "工位一正在处理上一任务"),
                    )
            else:
                try:
                    _process_station1_trigger(
                        camera,
                        adapter,
                        config,
                        event_queue,
                        plc_result_queue,
                        request_id,
                        trigger_algorithm,
                        command.get("plc_dispatched_at"),
                    )
                except CameraDisconnectedError as exc:
                    close_error = ""
                    try:
                        camera.close()
                    except Exception as close_exc:
                        close_error = str(close_exc)
                    camera = None
                    outage_started_at = time.monotonic()
                    reconnect_attempt = 0
                    next_connect_at = 0.0
                    _emit(
                        event_queue,
                        "S1",
                        "DISCONNECTED",
                        error=str(exc),
                        error_code=f"0x{exc.error_code:08x}",
                        operation=exc.operation,
                        close_error=close_error or None,
                        current_stage="运行中相机断线，旧句柄已释放，等待自动重连",
                        reason=(
                            "工位一运行中相机断线：MVS SDK报告设备已断开连接；"
                            "软件已停止复用失效句柄。可能原因包括相机上电尚未稳定、"
                            "网线链路重置、供电波动或设备重启，需结合现场供电与网络日志确认"
                        ),
                    )
                else:
                    _emit(event_queue, "S1", "READY")
                finally:
                    gate.end()
    if camera is not None:
        camera.close()
    _emit(event_queue, "S1", "STOPPED")


def _process_station2_image(
    path: Path,
    adapter: Station2Algorithm,
    state: Station2State,
    config: Any,
    event_queue: Any,
    plc_result_queue: Any | None = None,
    request_id: int | None = None,
    algorithm_override: str | None = None,
) -> None:
    task_id = path.stem
    created_at = datetime.now()
    algorithm = algorithm_override or state.snapshot_algorithm()
    task = InspectionTask(task_id, "S2", path, created_at, algorithm)
    task_dir = Path(tempfile.mkdtemp(prefix=f"{task_id}_"))
    archive_dir = _picture_root(config) / "station2" / "source" / created_at.strftime("%Y-%m-%d")
    error_dir = _picture_root(config) / "station2" / "error" / created_at.strftime("%Y-%m-%d")
    archive_dir.mkdir(parents=True, exist_ok=True)
    error_dir.mkdir(parents=True, exist_ok=True)
    success = False
    plc_result = PlcInspectionResult("S2", False, request_id, "工位二任务未完成")
    try:
        _emit(
            event_queue,
            "S2",
            "PROCESSING",
            task_id=task_id,
            request_id=request_id,
            algorithm=algorithm,
            current_stage="算法处理中",
        )
        outcome = adapter.process_one(path, algorithm, task_dir)
        outcome_result = build_plc_result("S2", algorithm, outcome)
        plc_result = outcome_result
        if request_id is not None:
            plc_result = _correlate_result(outcome_result, request_id)
        debug_path = publish_debug(outcome, task, config.output_root)
        if config.debug.save_intermediate_images:
            publish_intermediate_images(task_dir, outcome.debug_path, task, config.output_root)
        success = bool(outcome.ok)
        _emit(
            event_queue,
            "S2",
            "RESULT",
            task_id=task_id,
            algorithm=algorithm,
            ok=outcome.ok,
            reason=outcome_result.reason or ("检测通过" if outcome.ok else "检测未通过"),
            debug_path=str(debug_path),
            error=outcome.error,
            angle=plc_result.angle_deg if plc_result.ok else None,
            request_id=request_id,
            diagnostic_stage=outcome.metadata.get("diagnostic_stage"),
            diagnostic_hint=outcome.metadata.get("diagnostic_hint"),
            current_stage=(
                (
                    f"算法失败：{outcome.metadata.get('diagnostic_stage')}"
                    if not outcome.ok and outcome.metadata.get("diagnostic_stage")
                    else "检测结果已生成，等待PLC回写"
                )
                if request_id is not None
                else (
                    f"算法失败：{outcome.metadata.get('diagnostic_stage')}"
                    if not outcome.ok and outcome.metadata.get("diagnostic_stage")
                    else "软件触发检测结果已生成"
                )
            ),
        )
    except Exception as exc:
        plc_result = PlcInspectionResult("S2", False, request_id, str(exc))
        _emit(
            event_queue,
            "S2",
            "ERROR",
            task_id=task_id,
            algorithm=algorithm,
            error=str(exc),
            reason=_exception_reason("工位二图片处理失败", exc),
            traceback=traceback.format_exc(),
        )
    finally:
        if request_id is not None:
            _offer_plc_result(plc_result_queue, event_queue, plc_result)
        try:
            finalize_source(
                path,
                success,
                config.station2.keep_source_image,
                archive_dir,
                error_dir,
            )
        except Exception as exc:
            _emit(
                event_queue,
                "S2",
                "SOURCE_FINALIZE_ERROR",
                task_id=task_id,
                error=str(exc),
                reason=_exception_reason("工位二原图归档失败", exc),
            )
        shutil.rmtree(task_dir, ignore_errors=True)
        _emit(
            event_queue,
            "S2",
            "READY",
            current_stage="当前请求已完成，等待下一次触发",
            pending_request_id=None,
            queued_count=0,
        )


def _discard_unmatched_station2_paths(
    paths: list[Path],
    config: Any,
    event_queue: Any,
    reason: str,
) -> int:
    """Quarantine stable FTP images that have no trigger to correlate with.

    SCMVS can be left in continuous-run mode. Such images must never become
    implicit inspection requests: associating them with the next PLC/manual
    trigger would inspect the wrong product. Keep them for diagnosis in the
    station error folder and make the decision visible in the event log.
    """
    if not paths:
        return 0
    error_dir = (
        _picture_root(config)
        / "station2"
        / "error"
        / datetime.now().strftime("%Y-%m-%d")
    )
    discarded = 0
    for path in paths:
        try:
            destination = finalize_source(
                path,
                False,
                True,
                error_dir,
                error_dir,
            )
            discarded += 1
            _emit(
                event_queue,
                "S2",
                "FTP_IMAGE_IGNORED",
                task_id=path.stem,
                current_stage="无待处理触发，图片未关联检测",
                reason=reason,
                path=str(destination or path),
            )
        except OSError as exc:
            _emit(
                event_queue,
                "S2",
                "FTP_IMAGE_IGNORE_ERROR",
                task_id=path.stem,
                error=str(exc),
                reason="未关联图片移入错误目录失败",
            )
    return discarded


def _discard_unmatched_station2_images(
    intake: FtpIntake,
    config: Any,
    event_queue: Any,
    reason: str,
) -> int:
    return _discard_unmatched_station2_paths(
        intake.poll_once(),
        config,
        event_queue,
        reason,
    )


def station2_worker(
    command_queue: Any,
    event_queue: Any,
    config_path: str,
    plc_result_queue: Any | None = None,
) -> None:
    config = load_runtime_config(config_path)
    state = Station2State(config.station2.algorithm)
    station2_root = resolve_release_path(
        Path(config_path),
        config.station2.algorithm_root,
    )
    try:
        adapter = Station2Algorithm.from_script(
            station2_root / "cover_detector.py",
            station2_root / "config1.json",
            station2_root / "config2.json",
        )
    except Exception as exc:
        _emit(
            event_queue,
            "S2",
            "ERROR",
            error=str(exc),
            reason=_exception_reason("工位二算法初始化失败", exc),
            traceback=traceback.format_exc(),
        )
        _emit(event_queue, "S2", "STOPPED")
        return
    _emit(event_queue, "S2", "STARTING", current_stage="加载算法和图片接收链路")
    intake = FtpIntake(
        config.station2.incoming_dir,
        config.station2.processing_dir,
        config.station2.file_stable_checks,
        config.station2.file_stable_interval_ms / 1000.0,
    )
    # Verify the actual FTP landing directory is writable before advertising
    # READY. This is a local software-side check and does not generate a
    # camera exposure.
    incoming_dir = getattr(intake, "incoming_dir", None)
    if incoming_dir is not None:
        readiness_probe = Path(incoming_dir) / ".tongxun-ready-probe"
        try:
            readiness_probe.write_text("ready", encoding="ascii")
            readiness_probe.unlink(missing_ok=True)
        except OSError as exc:
            reason = _exception_reason("工位二FTP图片目录不可写", exc)
            _emit(event_queue, "S2", "DISCONNECTED", current_stage="FTP图片目录不可写", error=str(exc), reason=reason)
            _emit(event_queue, "S2", "STOPPED", reason=reason)
            return
    ftp_port = getattr(config.ftp, "listen_port", None)
    if ftp_port is not None:
        try:
            with socket.create_connection(("127.0.0.1", int(ftp_port)), timeout=1.0):
                pass
        except OSError as exc:
            reason = _exception_reason("工位二FTP服务未监听", exc)
            _emit(event_queue, "S2", "DISCONNECTED", current_stage=f"本机FTP端口{ftp_port}不可用", error=str(exc), reason=reason)
            _emit(event_queue, "S2", "STOPPED", reason=reason)
            return
    trigger = ScmvsTcpTrigger(config.station2.network_trigger)
    pending: PendingStation2Request | None = None
    running = True
    _emit(event_queue, "S2", "READY_CHECK", current_stage="检查SCMVS网络触发端点")
    check_ready = getattr(trigger, "check_ready", None)
    if callable(check_ready):
        try:
            check_ready()
        except Exception as exc:
            reason = _exception_reason("工位二SCMVS未就绪", exc)
            _emit(
                event_queue,
                "S2",
                "DISCONNECTED",
                current_stage="SCMVS网络触发端点不可用",
                error=str(exc),
                reason=reason,
            )
            _emit(event_queue, "S2", "STOPPED", reason=reason)
            return
    _emit(
        event_queue,
        "S2",
        "READY",
        algorithm=state.snapshot_algorithm(),
        current_stage="PLC/算法/图片接收/SCMVS均已就绪",
        pending_request_id=None,
        queued_count=0,
    )
    while running:
        if pending is not None and time.monotonic() >= pending.deadline:
            request_id = pending.request_id
            pending = None
            timeout_type = "PLC_IMAGE_TIMEOUT" if request_id is not None else "MANUAL_IMAGE_TIMEOUT"
            incoming_snapshot: list[dict[str, object]] = []
            incoming_scan_error = ""
            incoming_dir = Path(config.station2.incoming_dir)
            try:
                for image_path in sorted(
                    (
                        path
                        for path in incoming_dir.iterdir()
                        if path.is_file() and path.suffix.lower() in {".bmp", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}
                    ),
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )[:10]:
                    incoming_snapshot.append(
                        {
                            "name": image_path.name,
                            "size": image_path.stat().st_size,
                            "mtime": datetime.fromtimestamp(image_path.stat().st_mtime).isoformat(timespec="milliseconds"),
                        }
                    )
            except OSError as exc:
                incoming_scan_error = str(exc)
            _emit(
                event_queue,
                "S2",
                timeout_type,
                request_id=request_id,
                current_stage="图片等待超时，正在回写NG并恢复READY",
                reason="等待工位二图片超时",
                incoming_dir=str(incoming_dir),
                incoming_image_count=len(incoming_snapshot),
                incoming_files=incoming_snapshot,
                incoming_scan_error=incoming_scan_error,
                ftp_port=ftp_port,
            )
            if request_id is not None:
                _offer_plc_result(
                    plc_result_queue,
                    event_queue,
                    PlcInspectionResult("S2", False, request_id, "等待工位二图片超时"),
                )
            _emit(
                event_queue,
                "S2",
                "READY",
                current_stage="图片超时已处理，等待下一次触发",
                pending_request_id=None,
                queued_count=0,
            )
        try:
            while True:
                command = command_queue.get_nowait()
                command_type = command.get("type")
                if command_type == "stop":
                    running = False
                    break
                if command_type == "set_algorithm":
                    value = str(command.get("value"))
                    state.set_algorithm(value)
                    config = config.with_station2_algorithm(value)
                    save_runtime_config(config_path, config)
                    _emit(event_queue, "S2", "ALGORITHM_CHANGED", algorithm=value)
                elif command_type == "reload_config":
                    config = load_runtime_config(config_path)
                    state.set_algorithm(config.station2.algorithm)
                elif command_type == "trigger":
                    request_id = _command_request_id(command)
                    manual_trigger = request_id is None
                    trigger_algorithm = _command_algorithm(
                        command,
                        state.snapshot_algorithm(),
                    )
                    if _reject_for_low_disk_space(
                        config,
                        event_queue,
                        "S2",
                        plc_result_queue,
                        request_id,
                    ):
                        continue
                    _emit(
                        event_queue,
                        "S2",
                        "MANUAL_TRIGGER_RECEIVED" if manual_trigger else "PLC_TRIGGER_RECEIVED",
                        request_id=request_id,
                        source="UI" if manual_trigger else "PLC",
                        algorithm=trigger_algorithm,
                        current_stage=(
                            "已有检测处理中，等待有界队列调度"
                            if pending is not None
                            else "准备发送SCMVS触发"
                        ),
                    )
                    if pending is not None:
                        _emit(
                            event_queue,
                            "S2",
                            "BUSY_TRIGGER_REJECTED" if manual_trigger else "PLC_TRIGGER_REJECTED",
                            request_id=request_id,
                            pending_request_id=pending.request_id,
                            current_stage="触发已拒绝：当前请求仍在等待图片",
                            reason=(
                                "工位二已有待处理请求"
                                f"（request_id={pending.request_id}），本次触发被拒绝"
                            ),
                        )
                        continue
                    _discard_unmatched_station2_images(
                        intake,
                        config,
                        event_queue,
                        "触发前清理遗留FTP图片，避免与本次触发错配",
                    )
                    try:
                        trigger.send_trigger()
                    except Exception as exc:
                        _emit(
                            event_queue,
                            "S2",
                            "MANUAL_TRIGGER_ERROR" if manual_trigger else "PLC_TRIGGER_ERROR",
                            request_id=request_id,
                            error=str(exc),
                            reason=_exception_reason("工位二网络触发失败", exc),
                        )
                        if request_id is not None:
                            _offer_plc_result(
                                plc_result_queue,
                                event_queue,
                                PlcInspectionResult("S2", False, request_id, f"工位二网络触发失败：{exc}"),
                            )
                        # The failed trigger has already been converted into a PLC
                        # result. The worker is usable for a new request, but READY
                        # must carry the same stage metadata as the normal path so
                        # the UI does not show a bare, misleading state.
                        _emit(
                            event_queue,
                            "S2",
                            "READY",
                            current_stage="触发失败已处理，等待下一次触发",
                            pending_request_id=None,
                            queued_count=0,
                        )
                    else:
                        _emit(
                            event_queue,
                            "S2",
                            "SCMVS_TRIGGER_SENT",
                            request_id=request_id,
                            current_stage="等待SCMVS写入FTP图片",
                        )
                        _emit(
                            event_queue,
                            "S2",
                            "WAITING_FTP_IMAGE",
                            request_id=request_id,
                            current_stage="等待FTP图片稳定并接收",
                        )
                        pending = PendingStation2Request(
                            request_id,
                            time.monotonic()
                            + config.station2.network_trigger.image_timeout_ms / 1000.0,
                            trigger_algorithm,
                        )
        except queue.Empty:
            pass
        if not running:
            break
        if pending is not None:
            paths = intake.poll_once()
            if paths:
                # Exactly one stable image belongs to one trigger. Any other
                # files already present are unsolicited continuous-run output.
                path, *extra_paths = paths
                pending_request = pending
                pending = None
                _emit(
                    event_queue,
                    "S2",
                    "FTP_IMAGE_RECEIVED",
                    task_id=path.stem,
                    request_id=pending_request.request_id,
                    current_stage="已收到本次触发对应图片，进入算法处理",
                )
                _process_station2_image(
                    path,
                    adapter,
                    state,
                    config,
                    event_queue,
                    plc_result_queue,
                    pending_request.request_id,
                    pending_request.algorithm,
                )
                for extra_path in extra_paths:
                    _discard_unmatched_station2_paths(
                        extra_paths,
                        config,
                        event_queue,
                        "同一轮收到多张图片，仅第一张与触发关联",
                    )
        else:
            _discard_unmatched_station2_images(
                intake,
                config,
                event_queue,
                "没有待处理触发，忽略SCMVS连续运行产生的图片",
            )
        time.sleep(0.1)
    _emit(event_queue, "S2", "STOPPED")
