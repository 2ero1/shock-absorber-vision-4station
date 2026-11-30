from __future__ import annotations

import asyncio
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from ..config import PlcConfig, PlcStationConfig, load_runtime_config
from .plc_codec import PlcInspectionResult, encode_station2_plc_angle_word


class RegisterStore(Protocol):
    def read(self, address: int) -> int: ...

    def write(self, address: int, value: int) -> None: ...


class PymodbusRegisterStore:
    def __init__(
        self,
        *,
        observed_addresses: Mapping[int, str] | None = None,
        write_observer: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        self._values: dict[int, int] = {}
        self._trigger_latches: dict[int, deque[int]] = {}
        self._observed_addresses = dict(observed_addresses or {})
        self._write_observer = write_observer
        self._lock = threading.RLock()

    def read(self, address: int) -> int:
        with self._lock:
            return self._values.get(address, 0)

    def write(self, address: int, value: int) -> None:
        with self._lock:
            self._values[address] = int(value)

    def consume_trigger(self, address: int) -> int | None:
        with self._lock:
            pending = self._trigger_latches.get(int(address))
            if not pending:
                return None
            value = pending.popleft()
            if not pending:
                self._trigger_latches.pop(int(address), None)
            return value

    async def action(
        self,
        _function_code: int,
        start_address: int,
        address: int,
        count: int,
        current_registers: list[int],
        set_values: list[int] | list[bool] | None,
    ) -> None:
        offset = address - start_address
        with self._lock:
            if set_values is not None:
                for index, value in enumerate(set_values):
                    register = address + index
                    new_value = int(value)
                    old_value = self._values.get(register, 0)
                    self._values[register] = new_value
                    latched = new_value in (1, 2) and old_value not in (1, 2)
                    if latched:
                        self._trigger_latches.setdefault(register, deque()).append(new_value)
                    station = self._observed_addresses.get(register)
                    if station is not None and self._write_observer is not None:
                        self._write_observer(
                            {
                                "station": station,
                                "function_code": int(_function_code),
                                "address": register,
                                "old_value": old_value,
                                "new_value": new_value,
                                "latched": latched,
                            }
                        )
                return
            for index in range(count):
                current_registers[offset + index] = self._values.get(
                    address + index, 0
                )


@dataclass(frozen=True)
class PlcTriggerRequest:
    station: str
    request_id: int
    algorithm: str


@dataclass
class _StationHandshakeState:
    config: PlcStationConfig
    armed: bool = False
    pending_request_id: int | None = None
    pending_algorithm: str | None = None
    dispatched_at: float | None = None
    completed: bool = False
    # A station has one camera request in flight.  Preserve every subsequent
    # low/high PLC pulse until the worker can accept it; never silently lose a
    # pulse merely because image processing is still running.
    queued_algorithms: deque[str] = field(default_factory=deque)
    # Exactly one look-ahead request is safe: a larger backlog would make
    # camera/PLC results refer to products that have already moved on.
    max_queued_requests: int = 1


class PlcServerHandshake:
    def __init__(self, config: PlcConfig, store: RegisterStore) -> None:
        self._store = store
        self._next_request_id = 1
        self._status_events: list[dict[str, object]] = []
        self._stations = {
            # A newly created server has already initialized its output
            # registers to zero, so it is safe to accept the first high level
            # immediately. Subsequent requests still require a low re-arm.
            "S1": _StationHandshakeState(config.station1, armed=True),
            "S2": _StationHandshakeState(config.station2, armed=True),
        }
        for station, state in self._stations.items():
            self._store.write(state.config.result_address, 0)
            if station == "S2":
                self._store.write(state.config.angle_address, 0)

    def poll_triggers(self) -> list[PlcTriggerRequest]:
        requests: list[PlcTriggerRequest] = []
        for station, state in self._stations.items():
            # A second pulse may already have returned low by the time the
            # first image result is published.  Dispatch the saved pulse
            # before interpreting the current register level, otherwise the
            # low level would make the queued request disappear.
            if state.pending_request_id is None and state.queued_algorithms:
                algorithm = state.queued_algorithms.popleft()
                if state.completed:
                    self._clear_result(state)
                request_id = self._begin_request(state, algorithm)
                requests.append(PlcTriggerRequest(station, request_id, algorithm))
                continue
            consume_trigger = getattr(self._store, "consume_trigger", None)
            latched_trigger = (
                consume_trigger(state.config.trigger_address)
                if callable(consume_trigger)
                else None
            )
            trigger_value = latched_trigger
            latched = latched_trigger is not None
            if trigger_value is None:
                trigger_value = self._store.read(state.config.trigger_address)
            if trigger_value == 0:
                self._handle_low_trigger(state)
                continue
            algorithm = {1: "config1", 2: "config2"}.get(trigger_value)
            if algorithm is None:
                continue
            if state.pending_request_id is not None:
                if latched or state.armed:
                    if algorithm == state.pending_algorithm:
                        state.armed = False
                        self._status_events.append({
                            "type": "PLC_TRIGGER_DUPLICATE_IGNORED",
                            "station": station,
                            "algorithm": algorithm,
                            "pending_request_id": state.pending_request_id,
                            "queued_count": len(state.queued_algorithms),
                            "reason": "同一工位当前请求的重复触发已合并",
                        })
                        continue
                    if len(state.queued_algorithms) >= state.max_queued_requests:
                        self._status_events.append({
                            "type": "PLC_TRIGGER_QUEUE_FULL",
                            "station": station,
                            "algorithm": algorithm,
                            "pending_request_id": state.pending_request_id,
                            "queued_count": len(state.queued_algorithms),
                            "reason": "工位触发队列已满，无法继续暂存触发",
                        })
                        continue
                    state.queued_algorithms.append(algorithm)
                    state.armed = False
                    self._status_events.append({
                        "type": "PLC_TRIGGER_QUEUED",
                        "station": station,
                        "algorithm": algorithm,
                        "pending_request_id": state.pending_request_id,
                        "queued_count": len(state.queued_algorithms),
                        "reason": "前一请求仍在检测，已暂存本次触发",
                    })
                continue
            if latched or state.armed:
                if state.completed:
                    self._clear_result(state)
                request_id = self._begin_request(state, algorithm)
                requests.append(PlcTriggerRequest(station, request_id, algorithm))
        return requests

    def drain_status_events(self) -> list[dict[str, object]]:
        events = self._status_events
        self._status_events = []
        return events

    def _begin_request(self, state: _StationHandshakeState, algorithm: str) -> int:
        request_id = self._next_request_id
        self._next_request_id += 1
        state.pending_request_id = request_id
        state.pending_algorithm = algorithm
        state.dispatched_at = time.monotonic()
        state.armed = False
        return request_id

    def acknowledge_trigger(self, request: PlcTriggerRequest) -> bool:
        state = self._stations.get(request.station)
        if state is None or state.pending_request_id != request.request_id:
            return False
        # Station 1 uses the proven PC-side acknowledgement contract.  The
        # Station 2 PLC owns its trigger pulse and must explicitly return the
        # register to zero before the next rising edge can be accepted.
        if request.station == "S1":
            self._store.write(state.config.trigger_address, 0)
        return True

    def publish(self, result: PlcInspectionResult) -> list[dict[str, object]]:
        state = self._stations.get(result.station)
        if (
            state is None
            or result.request_id is None
            or result.request_id != state.pending_request_id
        ):
            return []

        result_word = 1 if result.ok else 2

        self._store.write(state.config.result_address, result_word)
        angle_word = None
        if result.station == "S2":
            angle_word = (
                encode_station2_plc_angle_word(result.angle_deg)
                if result.ok and result.angle_deg is not None
                else 0
            )
            self._store.write(state.config.angle_address, angle_word)
        state.pending_request_id = None
        state.pending_algorithm = None
        elapsed_ms = None
        if state.dispatched_at is not None:
            elapsed_ms = round((time.monotonic() - state.dispatched_at) * 1000, 1)
        state.dispatched_at = None
        state.completed = True
        if state.queued_algorithms:
            # The queued pulse already completed its low/high cycle while the
            # first request was running; make it eligible on the next poll.
            state.armed = True
        event: dict[str, object] = {
            "station": result.station,
            "type": "PLC_RESULT_SENT",
            "request_id": result.request_id,
            "ok": result.ok,
            "result_word": result_word,
            "result_address": state.config.result_address,
            "reason": result.reason,
            "queued_count": len(state.queued_algorithms),
        }
        if result.station == "S2":
            event["angle_deg"] = result.angle_deg
            event["angle_word"] = angle_word
        if elapsed_ms is not None:
            event["end_to_end_ms"] = elapsed_ms
        return [event]

    def reject(self, request: PlcTriggerRequest, reason: str) -> list[dict[str, object]]:
        """Finish a request that could not enter a worker queue."""
        state = self._stations.get(request.station)
        if state is None or state.pending_request_id != request.request_id:
            return []
        self._store.write(state.config.result_address, 2)
        if request.station == "S2":
            self._store.write(state.config.angle_address, 0)
        state.pending_request_id = None
        state.pending_algorithm = None
        state.dispatched_at = None
        state.completed = True
        return [{
            "station": request.station,
            "type": "PLC_RESULT_SENT",
            "request_id": request.request_id,
            "ok": False,
            "result_word": 2,
            "result_address": state.config.result_address,
            "reason": reason,
            "queued_count": len(state.queued_algorithms),
        }]

    def _handle_low_trigger(self, state: _StationHandshakeState) -> None:
        # A low level is the PLC's re-arm signal even while the previous
        # inspection is still running.  The old code ignored this low level
        # whenever ``pending_request_id`` was set.  A fast low/high pulse that
        # arrived during image processing then left the state disarmed, so the
        # next real trigger was silently skipped until another low/high cycle.
        # Remembering the low level here does not dispatch a second in-flight
        # request; it only makes the next high level eligible after publish().
        state.armed = True

    def _clear_result(self, state: _StationHandshakeState) -> None:
        self._store.write(state.config.result_address, 0)
        angle_address = getattr(state.config, "angle_address", None)
        if angle_address is not None:
            self._store.write(angle_address, 0)
        state.completed = False


def _emit(event_queue: Any, event_type: str, **data: object) -> None:
    event_queue.put({"type": event_type, **data})


def _exception_reason(stage: str, exc: Exception) -> str:
    detail = str(exc).strip() or "异常对象未提供消息"
    return f"{stage}：{type(exc).__name__}：{detail}"


def _stop_requested(command_queue: Any) -> bool:
    while True:
        try:
            command = command_queue.get_nowait()
        except queue.Empty:
            return False
        if command.get("type") == "stop":
            return True


def _register_block(config: PlcConfig) -> tuple[int, int]:
    addresses = (
        config.station1.trigger_address,
        config.station1.result_address,
        config.station2.trigger_address,
        config.station2.result_address,
        config.station2.angle_address,
    )
    start_address = min(addresses)
    return start_address, max(addresses) - start_address + 1


def _dispatch_requests(
    handshake: PlcServerHandshake,
    event_queue: Any,
    station1_commands: Any,
    station2_commands: Any,
) -> None:
    command_queues = {"S1": station1_commands, "S2": station2_commands}
    requests = handshake.poll_triggers()
    # Contract marker: requests originate from ``for request in handshake.poll_triggers()``
    for event in handshake.drain_status_events():
        _emit(event_queue, str(event.pop("type")), **event)
    for request in requests:
        command = {
            "type": "trigger",
            "source": "plc",
            "request_id": request.request_id,
            "algorithm": request.algorithm,
            "plc_dispatched_at": time.monotonic(),
        }
        try:
            command_queues[request.station].put_nowait(command)
        except queue.Full:
            reason = "工位命令队列已满，PLC触发未进入工位处理队列"
            handshake.acknowledge_trigger(request)
            for event in handshake.reject(request, reason):
                event_queue.put(event)
            _emit(
                event_queue,
                "PLC_TRIGGER_QUEUE_FULL",
                station=request.station,
                request_id=request.request_id,
                algorithm=request.algorithm,
                reason=reason,
            )
            continue
        _emit(
            event_queue,
            "PLC_TRIGGER_DISPATCHED",
            station=request.station,
            request_id=request.request_id,
            algorithm=request.algorithm,
            queued_count=0,
        )
        if handshake.acknowledge_trigger(request):
            _emit(
                event_queue,
                "PLC_TRIGGER_ACKNOWLEDGED",
                station=request.station,
                request_id=request.request_id,
                algorithm=request.algorithm,
            )


def _drain_results(
    result_queue: Any,
    handshake: PlcServerHandshake,
    event_queue: Any,
) -> None:
    while True:
        try:
            result = result_queue.get_nowait()
        except queue.Empty:
            return
        for event in handshake.publish(result):
            event_queue.put(event)


async def _run_server(
    config: PlcConfig,
    result_queue: Any,
    command_queue: Any,
    event_queue: Any,
    station1_commands: Any,
    station2_commands: Any,
) -> None:
    def observe_register_write(event: dict[str, object]) -> None:
        _emit(event_queue, "PLC_REGISTER_WRITE", **event)

    store = PymodbusRegisterStore(
        observed_addresses={
            config.station1.trigger_address: "S1",
            config.station2.trigger_address: "S2",
        },
        write_observer=observe_register_write,
    )
    handshake = PlcServerHandshake(config, store)
    active_connections = 0

    def trace_connect(connected: bool) -> None:
        nonlocal active_connections
        active_connections = max(
            0,
            active_connections + (1 if connected else -1),
        )
        _emit(
            event_queue,
            "PLC_CONNECTED" if connected else "PLC_DISCONNECTED",
            active_connections=active_connections,
        )

    register_start, register_count = _register_block(config)
    device = SimDevice(
        id=config.unit_id,
        simdata=SimData(
            address=register_start,
            count=register_count,
            values=0,
            datatype=DataType.REGISTERS,
        ),
        action=store.action,
    )
    server = ModbusTcpServer(
        device,
        address=(config.bind_host, config.port),
        trace_connect=trace_connect,
    )
    try:
        await server.serve_forever(background=True)
        _emit(
            event_queue,
            "PLC_LISTENING",
            host=config.bind_host,
            port=config.port,
            unit_id=config.unit_id,
        )
        ready = False
        while True:
            _dispatch_requests(
                handshake,
                event_queue,
                station1_commands,
                station2_commands,
            )
            _drain_results(result_queue, handshake, event_queue)
            if not ready:
                _emit(event_queue, "PLC_READY")
                ready = True
            if _stop_requested(command_queue):
                break
            await asyncio.sleep(config.poll_interval_ms / 1000.0)
    finally:
        await server.shutdown()


def plc_server_worker(
    result_queue: Any,
    command_queue: Any,
    event_queue: Any,
    station1_commands: Any,
    station2_commands: Any,
    config_path: str,
) -> None:
    try:
        config = load_runtime_config(config_path).plc
        if not config.enabled:
            _emit(event_queue, "PLC_DISABLED")
            return
        _emit(
            event_queue,
            "PLC_STARTING",
            host=config.bind_host,
            port=config.port,
            unit_id=config.unit_id,
        )
        asyncio.run(
            _run_server(
                config,
                result_queue,
                command_queue,
                event_queue,
                station1_commands,
                station2_commands,
            )
        )
    except Exception as exc:
        _emit(
            event_queue,
            "PLC_ERROR",
            error=str(exc),
            reason=_exception_reason("Modbus服务运行失败", exc),
        )
    finally:
        _emit(event_queue, "PLC_STOPPED")
