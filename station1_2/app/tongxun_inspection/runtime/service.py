from __future__ import annotations

import copy
import logging
import threading
import time
from datetime import date
from collections import deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from ..config import load_runtime_config, save_runtime_config
from ..controller import InspectionController
from ..observability.runtime_health import (
    cleanup_oldest_files_until_free_space,
    localize_reason,
)


LOGGER = logging.getLogger(__name__)
STATIONS = frozenset({"S1", "S2"})
PLC_STATE_EVENTS = frozenset(
    {
        "PLC_STARTING",
        "PLC_LISTENING",
        "PLC_READY",
        "PLC_DISABLED",
        "PLC_CONNECTED",
        "PLC_DISCONNECTED",
        "PLC_ERROR",
        "PLC_STOPPED",
    }
)
STATION_PROCESS_EVENTS = frozenset(
    {
        "STARTING",
        "READY_CHECK",
        "RECONNECTING",
        "CAMERA_RECONNECTED",
        "STARTED",
        "READY",
        "PLC_TRIGGER_RECEIVED",
        "PLC_TRIGGER_QUEUED",
        "PLC_TRIGGER_QUEUE_FULL",
        "PLC_TRIGGER_DISPATCHED",
        "PLC_TRIGGER_ACKNOWLEDGED",
        "MANUAL_TRIGGER_RECEIVED",
        "SCMVS_TRIGGER_SENT",
        "WAITING_FTP_IMAGE",
        "FTP_IMAGE_RECEIVED",
        "PROCESSING",
        "RESULT",
        "ERROR",
        "DISCONNECTED",
        "UNBOUND",
        "STOPPED",
    }
)


class ServiceConflict(RuntimeError):
    pass


class ServiceClosed(RuntimeError):
    pass


def _camel_key(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in tail)


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(timespec="milliseconds")
    if isinstance(value, Mapping):
        return {_camel_key(str(key)): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_value(item) for item in value]
    return str(value)


def _created_at(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
            return parsed.isoformat(timespec="milliseconds")
        except ValueError:
            pass
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _ensure_station_output_directories(output_root: Path) -> None:
    for station in ("station1", "station2"):
        (output_root / station / "debug").mkdir(parents=True, exist_ok=True)


def api_event(raw_event: Mapping[str, Any], event_id: int) -> dict[str, Any]:
    event = {
        _camel_key(str(key)): _json_value(value)
        for key, value in raw_event.items()
    }
    event["eventId"] = event_id
    event["createdAt"] = _created_at(event.get("createdAt") or event.get("time"))
    event_type = str(event.get("type") or "UNKNOWN")
    if event_type in PLC_STATE_EVENTS and not event.get("station"):
        event["station"] = "PLC"
    if not event.get("displayReason"):
        raw_reason = str(event.get("reason") or event.get("error") or "").strip()
        if raw_reason:
            event["displayReason"] = localize_reason(raw_reason)
    if event_type == "RESULT":
        event["judgement"] = "OK" if event.get("ok") is True else "NG"
        task_id = event.get("taskId")
        if task_id:
            event["imageUrl"] = f"/api/v1/images/{task_id}"
    raw_reason = event.get("reason") or event.get("error")
    if raw_reason:
        event["displayReason"] = localize_reason(raw_reason)
    return event


class InspectionRuntimeService:
    def __init__(
        self,
        config_path: Path | str,
        *,
        controller: Any | None = None,
        controller_factory: Callable[[Path | str], Any] = InspectionController,
        history_limit: int | None = None,
    ) -> None:
        self.config_path = Path(config_path).resolve()
        config = load_runtime_config(self.config_path)
        _ensure_station_output_directories(config.output_root)
        limit = history_limit or config.service.event_history_limit
        if limit <= 0:
            raise ValueError("事件缓存上限必须大于0")
        self.controller = controller or controller_factory(self.config_path)
        self._lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._events: deque[dict[str, Any]] = deque(maxlen=limit)
        self._latest_results: dict[str, dict[str, Any]] = {}
        self._image_paths: dict[str, Path] = {}
        self._station_status = {"S1": "STOPPED", "S2": "STOPPED"}
        self._station_local_ready = {"S1": False, "S2": False}
        self._plc_status = "STOPPED" if config.plc.enabled else "DISABLED"
        self._plc_server_ready = not config.plc.enabled
        self._plc_client_connections = 0
        self._next_event_id = 1
        self._runtime_running = False
        self._transitioning: str | None = None
        self._closed = False
        self._started_at = time.monotonic()
        self._pump_stop = threading.Event()
        self._pump_thread: threading.Thread | None = None
        self._cleanup_thread: threading.Thread | None = None

    def _emit_service_event(self, event: Mapping[str, Any]) -> None:
        emitter = getattr(self.controller, "emit_event", None)
        if callable(emitter):
            emitter(dict(event))
            return
        # 测试控制器或兼容控制器没有事件队列时，仍让 API 事件流可见。
        self.ingest_events([dict(event)])

    def start_event_pump(self) -> None:
        with self._lock:
            if self._closed:
                raise ServiceClosed("后台服务已关闭")
            if self._pump_thread is not None and self._pump_thread.is_alive():
                return
            self._pump_stop.clear()
            self._pump_thread = threading.Thread(
                target=self._pump_loop,
                name="tongxun-http-events",
                daemon=True,
            )
            self._pump_thread.start()
            if self._cleanup_thread is None or not self._cleanup_thread.is_alive():
                self._cleanup_thread = threading.Thread(
                    target=self._cleanup_loop,
                    name="tongxun-disk-cleanup",
                    daemon=True,
                )
                self._cleanup_thread.start()

    def _pump_loop(self) -> None:
        while not self._pump_stop.wait(0.1):
            try:
                self.poll_controller_events()
            except Exception:
                LOGGER.exception("读取运行时事件失败")

    def _cleanup_loop(self) -> None:
        interval = max(
            10,
            int(load_runtime_config(self.config_path).debug.disk_cleanup_interval_seconds),
        )
        while not self._pump_stop.wait(interval):
            try:
                config = load_runtime_config(self.config_path)
                roots = (
                    config.logging.directory,
                    config.output_root,
                    config.data_root / "picture" / "station1",
                    config.data_root / "picture" / "station2" / "error",
                )
                deleted = cleanup_oldest_files_until_free_space(
                    roots,
                    config.debug.disk_cleanup_threshold_gb,
                )
                if deleted:
                    LOGGER.warning(
                        "DISK_CLEANUP: free space below %sGB; deleted %s oldest log/image files",
                        config.debug.disk_cleanup_threshold_gb,
                        len(deleted),
                    )
            except Exception:
                LOGGER.exception("磁盘空间自动清理失败")

    def poll_controller_events(self) -> list[dict[str, Any]]:
        with self._poll_lock:
            raw_events = self.controller.poll_events()
        return self.ingest_events(raw_events)

    def ingest_events(
        self, raw_events: list[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        accepted: list[dict[str, Any]] = []
        with self._condition:
            for raw_event in raw_events:
                event = api_event(raw_event, self._next_event_id)
                self._next_event_id += 1
                self._events.append(event)
                accepted.append(event)
                event_type = str(event.get("type") or "UNKNOWN")
                station = str(event.get("station") or "")
                if event_type in PLC_STATE_EVENTS:
                    if event_type == "PLC_READY":
                        self._plc_server_ready = True
                        self._plc_status = (
                            "CONNECTED"
                            if self._plc_client_connections > 0
                            else "WAITING_CLIENT"
                        )
                    elif event_type in {"PLC_CONNECTED", "PLC_DISCONNECTED"}:
                        active_connections = event.get("activeConnections")
                        if isinstance(active_connections, int) and not isinstance(
                            active_connections, bool
                        ):
                            self._plc_client_connections = max(0, active_connections)
                        elif event_type == "PLC_CONNECTED":
                            self._plc_client_connections += 1
                        else:
                            self._plc_client_connections = max(
                                0, self._plc_client_connections - 1
                            )
                        self._plc_status = (
                            "CONNECTED"
                            if self._plc_client_connections > 0
                            else "DISCONNECTED"
                        )
                    elif event_type in {"PLC_STARTING", "PLC_ERROR", "PLC_STOPPED"}:
                        self._plc_server_ready = False
                        self._plc_client_connections = 0
                        self._plc_status = event_type.removeprefix("PLC_")
                    else:
                        self._plc_status = event_type.removeprefix("PLC_")
                elif station in STATIONS and event_type in STATION_PROCESS_EVENTS:
                    self._station_status[station] = event_type
                    if event_type == "READY":
                        self._station_local_ready[station] = True
                    elif event_type in {
                        "STARTING",
                        "READY_CHECK",
                        "RECONNECTING",
                        "CAMERA_RECONNECTED",
                        "DISCONNECTED",
                        "ERROR",
                        "STOPPED",
                        "UNBOUND",
                    }:
                        self._station_local_ready[station] = False
                if event_type == "RESULT" and station in STATIONS:
                    self._latest_results[station] = event
                    task_id = event.get("taskId")
                    debug_path = event.get("debugPath")
                    if task_id and debug_path:
                        self._image_paths[str(task_id)] = Path(str(debug_path)).resolve()
            if accepted:
                self._condition.notify_all()
        return copy.deepcopy(accepted)

    def start_runtime(self) -> dict[str, Any]:
        with self._operation_lock:
            with self._lock:
                self._require_open()
                if self._runtime_running:
                    return {"accepted": False, "runtimeRunning": True}
                if self._transitioning is not None:
                    raise ServiceConflict(f"运行时正在{self._transitioning}，请稍后重试")
                self._transitioning = "启动"
                self._station_status = {"S1": "STARTING", "S2": "STARTING"}
                self._station_local_ready = {"S1": False, "S2": False}
                self._latest_results.clear()
                if load_runtime_config(self.config_path).plc.enabled:
                    self._plc_status = "STARTING"
                    self._plc_server_ready = False
                    self._plc_client_connections = 0
            try:
                self.controller.start()
            except Exception:
                try:
                    self.controller.stop()
                except Exception:
                    LOGGER.exception("启动失败后的运行时清理也失败")
                with self._lock:
                    self._station_status = {"S1": "ERROR", "S2": "ERROR"}
                    self._station_local_ready = {"S1": False, "S2": False}
                    self._plc_status = "ERROR"
                    self._plc_server_ready = False
                    self._plc_client_connections = 0
                raise
            finally:
                with self._lock:
                    self._transitioning = None
            with self._lock:
                self._runtime_running = True
            return {"accepted": True, "runtimeRunning": True}

    def stop_runtime(self) -> dict[str, Any]:
        with self._operation_lock:
            with self._lock:
                if not self._runtime_running:
                    return {"accepted": False, "runtimeRunning": False}
                if self._transitioning is not None:
                    raise ServiceConflict(f"运行时正在{self._transitioning}，请稍后重试")
                self._transitioning = "停止"
                self._station_status = {"S1": "STOPPING", "S2": "STOPPING"}
                self._station_local_ready = {"S1": False, "S2": False}
                self._plc_status = "STOPPING"
                self._plc_server_ready = False
                self._plc_client_connections = 0
            try:
                self.controller.stop()
                self.poll_controller_events()
            finally:
                with self._lock:
                    self._runtime_running = False
                    self._transitioning = None
                    self._station_status = {"S1": "STOPPED", "S2": "STOPPED"}
                    self._station_local_ready = {"S1": False, "S2": False}
                    config = load_runtime_config(self.config_path)
                    self._plc_status = "STOPPED" if config.plc.enabled else "DISABLED"
                    self._plc_server_ready = not config.plc.enabled
                    self._plc_client_connections = 0
            return {"accepted": True, "runtimeRunning": False}

    def trigger_station1(self, algorithm: str = "config1") -> None:
        if algorithm not in {"config1", "config2"}:
            raise ValueError("工位一软件触发只允许config1或config2")
        with self._lock:
            self._require_running()
            status = self._station_status["S1"]
            config = load_runtime_config(self.config_path)
            plc_ready = (not config.plc.enabled) or (
                self._plc_server_ready and self._plc_client_connections > 0
            )
            if status != "READY" or not self._station_local_ready["S1"] or not plc_ready:
                effective_status = status if status != "READY" else "WAITING_PLC"
                reason = f"工位一当前状态为{effective_status}，全链路READY后才允许触发；本次触发未缓存"
                self._emit_service_event(
                    {
                        "station": "S1",
                        "type": "TRIGGER_REJECTED",
                        "source": "UI",
                        "algorithm": algorithm,
                        "status": effective_status,
                        "reason": reason,
                    }
                )
                raise ServiceConflict(reason)
        self.controller.trigger_station1(algorithm)

    def trigger_station2(self, algorithm: str = "config1") -> None:
        if algorithm not in {"config1", "config2"}:
            raise ValueError("工位二软件触发只允许config1或config2")
        with self._lock:
            self._require_running()
            status = self._station_status["S2"]
            config = load_runtime_config(self.config_path)
            plc_ready = (not config.plc.enabled) or (
                self._plc_server_ready and self._plc_client_connections > 0
            )
            if status != "READY" or not self._station_local_ready["S2"] or not plc_ready:
                effective_status = status if status != "READY" else "WAITING_PLC"
                reason = f"工位二当前状态为{effective_status}，全链路READY后才允许触发；本次触发未缓存"
                self._emit_service_event(
                    {
                        "station": "S2",
                        "type": "TRIGGER_REJECTED",
                        "source": "UI",
                        "algorithm": algorithm,
                        "status": effective_status,
                        "reason": reason,
                    }
                )
                raise ServiceConflict(reason)
        self.controller.trigger_station2(algorithm)

    def reconnect_station1(self) -> None:
        with self._lock:
            self._require_running()
            if self._station_status["S1"] == "PROCESSING":
                raise ServiceConflict("工位一正在处理任务，不能重新连接相机")
        self.controller.reconnect_station1()

    def set_product_type(self, value: str) -> dict[str, Any]:
        if value not in {"config1", "config2"}:
            raise ValueError("productType只允许config1或config2")
        with self._operation_lock:
            config = load_runtime_config(self.config_path)
            save_runtime_config(self.config_path, config.with_product_algorithm(value))
            with self._lock:
                running = self._runtime_running
            if running:
                self.controller.set_product_algorithm(value)
        return {"productType": value, "effective": "nextTask" if running else "nextStart"}

    def settings(self) -> dict[str, Any]:
        config = load_runtime_config(self.config_path)
        return {
            "dataRoot": str(config.data_root),
            "outputRoot": str(config.output_root),
            "ftpToolPath": (
                "" if config.ftp.server_tool is None else str(config.ftp.server_tool)
            ),
            "productType": config.station2.algorithm,
            "saveIntermediateImages": config.debug.save_intermediate_images,
            "exposureTimeUs": config.station1.exposure_time_us,
            "gain": config.station1.gain,
            "cameraSerial": config.station1.camera_serial,
            "service": {
                "bindHost": config.service.bind_host,
                "port": config.service.port,
            },
        }

    def update_settings(self, values: Mapping[str, Any]) -> dict[str, Any]:
        allowed = {
            "dataRoot",
            "outputRoot",
            "ftpToolPath",
            "productType",
            "saveIntermediateImages",
            "exposureTimeUs",
            "gain",
        }
        unexpected = sorted(set(values) - allowed)
        if unexpected:
            raise ValueError(f"不允许修改的参数：{', '.join(unexpected)}")
        if not values:
            raise ValueError("至少提交一个可修改参数")

        with self._operation_lock:
            config = load_runtime_config(self.config_path)
            with self._lock:
                running = self._runtime_running
            if "dataRoot" in values and running:
                raise ServiceConflict("检测运行时已启动，请先停止运行再修改数据目录")
            if "dataRoot" in values and "outputRoot" in values:
                raise ValueError("dataRoot和outputRoot不能同时修改")

            updated = config
            if "dataRoot" in values:
                text = str(values["dataRoot"]).strip()
                if not text:
                    raise ValueError("dataRoot不能为空")
                data_root = Path(text).expanduser()
                if not data_root.is_absolute():
                    raise ValueError("dataRoot必须是绝对路径")
                data_root = data_root.resolve()
                for directory in (
                    data_root,
                    data_root / "results" / "station1" / "debug",
                    data_root / "results" / "station2" / "debug",
                    data_root / "picture" / "station1",
                    data_root / "picture" / "station2" / "incoming",
                    data_root / "picture" / "station2" / "processing",
                    data_root / "picture" / "station2" / "error",
                    data_root / "logs",
                ):
                    directory.mkdir(parents=True, exist_ok=True)
                updated = updated.with_data_root(data_root)

            output_root = config.output_root
            if "outputRoot" in values:
                text = str(values["outputRoot"]).strip()
                if not text:
                    raise ValueError("outputRoot不能为空")
                output_root = Path(text)
                output_root.mkdir(parents=True, exist_ok=True)
                if not output_root.is_dir():
                    raise ValueError("outputRoot必须是文件夹")
                _ensure_station_output_directories(output_root)
                updated = replace(updated, output_root=output_root)

            if "ftpToolPath" in values:
                text = str(values["ftpToolPath"]).strip()
                ftp_tool = None
                if text:
                    ftp_tool = Path(text).expanduser()
                    if not ftp_tool.is_absolute():
                        raise ValueError("ftpToolPath必须是绝对路径")
                    ftp_tool = ftp_tool.resolve()
                    if not ftp_tool.is_file():
                        raise ValueError(f"ftpToolPath文件不存在：{ftp_tool}")
                updated = replace(updated, ftp=replace(updated.ftp, server_tool=ftp_tool))
            product_type = str(values.get("productType", config.station2.algorithm))
            if product_type not in {"config1", "config2"}:
                raise ValueError("productType只允许config1或config2")
            save_intermediate = values.get(
                "saveIntermediateImages", config.debug.save_intermediate_images
            )
            if type(save_intermediate) is not bool:
                raise ValueError("saveIntermediateImages必须是布尔值")
            try:
                exposure = float(values.get("exposureTimeUs", config.station1.exposure_time_us))
                gain = float(values.get("gain", config.station1.gain))
            except (TypeError, ValueError) as exc:
                raise ValueError("exposureTimeUs和gain必须是数值") from exc
            if exposure <= 0:
                raise ValueError("exposureTimeUs必须大于0")
            if gain < 0:
                raise ValueError("gain必须大于等于0")

            reconnect_required = (
                exposure != config.station1.exposure_time_us or gain != config.station1.gain
            )
            updated = replace(
                updated,
                station1=replace(updated.station1, exposure_time_us=exposure, gain=gain),
                station2=replace(updated.station2, algorithm=product_type),
                debug=replace(
                    updated.debug, save_intermediate_images=save_intermediate
                ),
            )
            save_runtime_config(self.config_path, updated)
            if running:
                self.controller.reload_config()
                if reconnect_required:
                    self.controller.reconnect_station1()

        response = self.settings()
        response["runtimeReloadQueued"] = running
        response["station1ReconnectQueued"] = running and reconnect_required
        response["productTypeEffective"] = "nextTask" if running else "nextStart"
        return response

    def status(self) -> dict[str, Any]:
        config = load_runtime_config(self.config_path)
        with self._lock:
            plc_ready = (not config.plc.enabled) or (
                self._plc_server_ready and self._plc_client_connections > 0
            )
            station_ready = {
                station: bool(local_ready and plc_ready)
                for station, local_ready in self._station_local_ready.items()
            }
            effective_stations = {
                station: (
                    status
                    if status != "READY" or ready
                    else "WAITING_PLC"
                )
                for station, status in self._station_status.items()
                for ready in (station_ready[station],)
            }
            full_ready = bool(plc_ready and all(station_ready.values()))
            if full_ready:
                readiness_reason = "PLC、两工位算法、图片接收和触发链路均已就绪"
            elif config.plc.enabled and not self._plc_server_ready:
                readiness_reason = "等待PLC服务进入READY"
            elif config.plc.enabled and self._plc_client_connections <= 0:
                readiness_reason = "等待PLC客户端连接"
            else:
                missing = [station for station, ready in station_ready.items() if not ready]
                readiness_reason = f"等待{','.join(missing)}本地链路就绪"
            return {
                "runtimeRunning": self._runtime_running,
                "eventCursor": self._next_event_id - 1,
                "transitioning": self._transitioning,
                "productType": config.station2.algorithm,
                "stations": effective_stations,
                "plc": self._plc_status,
                "plcConnections": self._plc_client_connections,
                "readiness": {
                    "plc": plc_ready,
                    "localStations": copy.deepcopy(self._station_local_ready),
                    "stations": station_ready,
                    "fullReady": full_ready,
                    "reason": readiness_reason,
                },
                "processes": {
                    "station1": self._process_alive("station1_process"),
                    "station2": self._process_alive("station2_process"),
                    "plc": self._process_alive("plc_process"),
                },
                "latestResults": copy.deepcopy(self._latest_results),
            }

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "service": "ok",
                "runtimeRunning": self._runtime_running,
                "uptimeSeconds": round(time.monotonic() - self._started_at, 3),
            }

    def events_after(
        self, after: int, *, timeout_ms: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        if after < 0:
            raise ValueError("after不能小于0")
        if not 0 <= timeout_ms <= 30000:
            raise ValueError("timeoutMs必须在0到30000之间")
        if not 1 <= limit <= 200:
            raise ValueError("limit必须在1到200之间")
        deadline = time.monotonic() + timeout_ms / 1000.0
        with self._condition:
            while not any(int(event["eventId"]) > after for event in self._events):
                remaining = deadline - time.monotonic()
                if timeout_ms == 0 or remaining <= 0 or self._closed:
                    break
                self._condition.wait(remaining)
            oldest = int(self._events[0]["eventId"]) if self._events else self._next_event_id
            selected = [event for event in self._events if int(event["eventId"]) > after][
                :limit
            ]
            return {
                "events": copy.deepcopy(selected),
                "nextEventId": int(selected[-1]["eventId"]) if selected else after,
                "truncated": bool(self._events and after < oldest - 1),
            }

    def clear_events(self) -> dict[str, Any]:
        """Clear cached events plus today's operator and service logs."""
        with self._poll_lock:
            cleared_files = self.controller.clear_operator_and_service_logs()
            with self._condition:
                cleared_count = len(self._events)
                resume_cursor = self._next_event_id - 1
                self._events.clear()
                self._condition.notify_all()
        return {
            "clearedEventCount": cleared_count,
            "nextEventId": resume_cursor,
            "clearedLogFiles": cleared_files,
        }

    def latest_result(self, station: str) -> dict[str, Any]:
        normalized = station.upper()
        if normalized not in STATIONS:
            raise ValueError("station只允许S1或S2")
        with self._lock:
            result = self._latest_results.get(normalized)
            if result is None:
                raise KeyError(normalized)
            return copy.deepcopy(result)

    def image_path(self, task_id: str) -> Path:
        with self._lock:
            path = self._image_paths.get(task_id)
        if path is None:
            raise KeyError(task_id)
        if path.suffix.lower() not in {".jpg", ".jpeg"} or not path.is_file():
            raise FileNotFoundError(f"结果图不存在或不是JPEG：{path}")
        return path

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
        try:
            self.stop_runtime()
        finally:
            self._pump_stop.set()
            thread = self._pump_thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(2.0)
            cleanup_thread = self._cleanup_thread
            if cleanup_thread is not None and cleanup_thread is not threading.current_thread():
                cleanup_thread.join(2.0)
            with self._condition:
                self._closed = True
                self._condition.notify_all()

    def _process_alive(self, attribute: str) -> bool:
        process = getattr(self.controller, attribute, None)
        if process is None:
            return False
        try:
            return bool(process.is_alive())
        except Exception:
            return False

    def _require_open(self) -> None:
        if self._closed:
            raise ServiceClosed("后台服务已关闭")

    def _require_running(self) -> None:
        self._require_open()
        if not self._runtime_running:
            raise ServiceConflict("运行时尚未启动")
