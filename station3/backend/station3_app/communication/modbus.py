"""工位3三寄存器 Modbus TCP 服务：FC03读，FC06/FC16写配方。

仅使用标准库；地址是零基PDU偏移。相机/算法通过回调接入，不在通讯层加载。
"""
from __future__ import annotations

import math
import socket
import socketserver
import struct
import threading
from collections.abc import Callable
from dataclasses import dataclass

from ..config import PlcConfig

NO_ANGLE = 10
VALID_ANGLE_WORDS = frozenset((1, 2, 3))
RESULT_NONE = 0
RESULT_OK = 1
RESULT_NG = 2


class ModbusError(Exception):
    def __init__(self, code: int, message: str = "") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ModbusRequestContext:
    """一次PLC写入的传输上下文；不改变业务寄存器语义。"""

    transaction_id: int
    client_host: str
    client_port: int
    function: int
    address: int
    value: int


def angle_word(angle: object) -> int:
    """传输PLC角度/扇区字；Top1的0°/180°分别编码为1/2，Top2使用1/2/3。"""
    try:
        value = float(angle)
        if math.isfinite(value) and value.is_integer():
            value = int(value)
            if value == 0:
                return 1
            if value == 180:
                return 2
            if value in VALID_ANGLE_WORDS:
                return value
    except (ValueError, TypeError):
        pass
    return NO_ANGLE


class _TcpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class ModbusBlock:
    def __init__(
        self,
        config: PlcConfig,
        select_recipe: Callable[[int, ModbusRequestContext], None],
        event_callback: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        self.config = config
        self.select_recipe = select_recipe
        self.event_callback = event_callback
        # 40001是触发位，不是当前配方显示；通讯启动时必须处于未触发状态。
        self._recipe = 0
        # 处理中配方独立于40001镜像；PLC写0后仍用于识别同一轮重复触发。
        self._active_recipe: int | None = None
        self._result = RESULT_NONE
        self._angle = 0
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._connections: set[socket.socket] = set()
        self._running = threading.Event()
        self._server: _TcpServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def endpoint(self) -> tuple[str, int]:
        if self._server is None:
            return self.config.bind_host, self.config.port
        return self._server.server_address

    def publish_angle(self, angle: object) -> int:
        word = angle_word(angle)
        with self._lock:
            self._angle = word
        return word

    def publish_result(self, ok: bool, angle: object) -> tuple[int, int]:
        result = RESULT_OK if ok else RESULT_NG
        # 结果发布完成即重新布防：40001清0，40002/40003发布本件结果。
        word = angle_word(angle) if ok else 0
        with self._lock:
            self._recipe = 0
            self._active_recipe = None
            self._result = result
            self._angle = word
        return result, word

    def clear_result(self) -> None:
        with self._lock:
            self._result = RESULT_NONE
            self._angle = 0

    def start(self) -> None:
        if self._server is not None:
            return
        block = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                connection = self.request
                connection.settimeout(0.5)
                connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                peer = connection.getpeername()
                disconnect_reason = "服务停止"
                with block._lock:
                    block._connections.add(connection)
                block._emit_event({
                    "event": "connected",
                    "client_host": str(peer[0]),
                    "client_port": int(peer[1]),
                    "message": f"Modbus客户端已连接：{peer[0]}:{peer[1]}",
                })
                try:
                    while block._running.is_set():
                        header = block._receive(connection, 7)
                        if header is None:
                            disconnect_reason = "服务停止" if not block._running.is_set() else "对端关闭连接或未发送完整报文"
                            return
                        transaction, protocol, length, unit = struct.unpack(">HHHB", header)
                        if protocol != 0 or not 2 <= length <= 254:
                            disconnect_reason = f"协议字段非法：protocol={protocol}, length={length}"
                            block._emit_event({
                                "event": "protocol_error",
                                "client_host": str(peer[0]),
                                "client_port": int(peer[1]),
                                "transaction_id": transaction,
                                "message": f"Modbus报文被拒绝：{disconnect_reason}",
                            })
                            return
                        pdu = block._receive(connection, length - 1)
                        if pdu is None:
                            disconnect_reason = "对端关闭连接或未发送完整PDU"
                            return
                        response = block._respond(transaction, unit, pdu, peer)
                        connection.sendall(struct.pack(">HHHB", transaction, 0, len(response) + 1, unit) + response)
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as exc:
                    disconnect_reason = f"连接被对端关闭或重置：{type(exc).__name__}"
                    block._emit_event({
                        "event": "transport_error",
                        "client_host": str(peer[0]),
                        "client_port": int(peer[1]),
                        "message": f"Modbus通讯异常：{disconnect_reason}",
                    })
                except OSError as exc:
                    disconnect_reason = f"套接字异常：{type(exc).__name__}（错误码={getattr(exc, 'winerror', None) or getattr(exc, 'errno', None) or '未知'}）"
                    block._emit_event({
                        "event": "transport_error",
                        "client_host": str(peer[0]),
                        "client_port": int(peer[1]),
                        "message": f"Modbus通讯异常：{disconnect_reason}",
                    })
                finally:
                    with block._lock:
                        block._connections.discard(connection)
                    block._emit_event({
                        "event": "disconnected",
                        "client_host": str(peer[0]),
                        "client_port": int(peer[1]),
                        "message": f"Modbus客户端已断开：{peer[0]}:{peer[1]}，原因：{disconnect_reason}",
                    })

        try:
            self._server = _TcpServer((self.config.bind_host, self.config.port), Handler)
        except OSError as exc:
            code = getattr(exc, "winerror", None) or exc.errno
            raise RuntimeError(f"工位3通讯监听失败：{self.config.bind_host}:{self.config.port}，错误码{code}；请检查本机IP和端口占用") from exc
        self._running.set()
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.1},
                                        name="station3-modbus", daemon=True)
        self._thread.start()

    def _receive(self, connection: socket.socket, count: int) -> bytes | None:
        data = bytearray()
        while self._running.is_set() and len(data) < count:
            try:
                piece = connection.recv(count - len(data))
            except socket.timeout:
                continue
            if not piece:
                return None
            data.extend(piece)
        return bytes(data) if len(data) == count else None

    def _respond(self, transaction: int, unit: int, pdu: bytes, peer: tuple[str, int]) -> bytes:
        function = pdu[0]
        try:
            if unit != self.config.unit_id:
                raise ModbusError(11, "站号不匹配")
            if function == 3:
                if len(pdu) != 5:
                    raise ModbusError(3)
                address, count = struct.unpack(">HH", pdu[1:])
                if not 1 <= count <= 125:
                    raise ModbusError(3)
                with self._lock:
                    registers = {
                        self.config.recipe_address: self._recipe,
                        self.config.result_address: self._result,
                        self.config.angle_address: self._angle,
                    }
                    if any(address + i not in registers for i in range(count)):
                        raise ModbusError(2)
                    values = [registers[address + i] for i in range(count)]
                return bytes((function, count * 2)) + struct.pack(">" + "H" * count, *values)
            if function == 6:
                if len(pdu) != 5:
                    raise ModbusError(3)
                address, value = struct.unpack(">HH", pdu[1:])
                self._write_recipe(transaction, peer, function, address, value)
                return pdu
            if function == 16:
                if len(pdu) < 6:
                    raise ModbusError(3)
                address, count, byte_count = struct.unpack(">HHB", pdu[1:6])
                if count != 1 or byte_count != 2 or len(pdu) != 8:
                    raise ModbusError(3)
                self._write_recipe(transaction, peer, function, address, struct.unpack(">H", pdu[6:])[0])
                return struct.pack(">BHH", function, address, 1)
            raise ModbusError(1)
        except ModbusError as exc:
            self._emit_event({
                "event": "protocol_error",
                "client_host": str(peer[0]),
                "client_port": int(peer[1]),
                "transaction_id": transaction,
                "function": function,
                "error_code": exc.code,
                "message": f"Modbus请求被拒绝：功能码{function}，异常码{exc.code}，{str(exc) or '报文字段或业务条件不合法'}",
            })
            return bytes((function | 0x80, exc.code))
        except Exception as exc:
            self._emit_event({
                "event": "protocol_error",
                "client_host": str(peer[0]),
                "client_port": int(peer[1]),
                "transaction_id": transaction,
                "function": function,
                "error_code": 4,
                "message": f"Modbus请求处理异常：{type(exc).__name__}: {exc}",
            })
            return bytes((function | 0x80, 4))

    def _emit_event(self, event: dict[str, object]) -> None:
        event.setdefault("type", "modbus")
        if self.event_callback is None:
            return
        try:
            self.event_callback(event)
        except Exception:
            pass

    def _write_recipe(self, transaction: int, peer: tuple[str, int], function: int, address: int, value: int) -> None:
        if address != self.config.recipe_address:
            raise ModbusError(2, "角度只读，或地址未配置")
        if value not in (0, 1, 2):
            raise ModbusError(3, "触发地址只能写0、1或2")
        # 不持有数据锁调用算法回调，避免与结果发布线程形成锁循环。
        with self._write_lock:
            context = ModbusRequestContext(
                transaction_id=transaction,
                client_host=str(peer[0]),
                client_port=int(peer[1]),
                function=function,
                address=address,
                value=value,
            )
            if value == 0:
                with self._lock:
                    self._recipe = 0
                self._emit_event({
                    "event": "trigger_reset",
                    "client_host": context.client_host,
                    "client_port": context.client_port,
                    "transaction_id": context.transaction_id,
                    "function": context.function,
                    "address": context.address,
                    "value": context.value,
                    "message": "触发地址已写0复位，检测结果保持不变",
                })
                return
            with self._lock:
                duplicate = self._active_recipe == value
            if duplicate:
                self._emit_event({
                    "event": "trigger_duplicate",
                    "client_host": context.client_host,
                    "client_port": context.client_port,
                    "transaction_id": context.transaction_id,
                    "function": context.function,
                    "address": context.address,
                    "value": context.value,
                    "message": "处理中重复写入当前触发值，已正常确认且未重复触发",
                })
                return
            self.select_recipe(value, context)
            with self._lock:
                self._recipe = value
                self._active_recipe = value

    def stop(self) -> None:
        self._running.clear()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        with self._lock:
            connections = list(self._connections)
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
