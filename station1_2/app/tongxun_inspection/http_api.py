from __future__ import annotations

import json
import logging
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .runtime import InspectionRuntimeService, ServiceClosed, ServiceConflict


LOGGER = logging.getLogger(__name__)
API_VERSION = "v1"
CLIENT_HEADER = "X-Tongxun-Client"
CLIENT_HEADER_VALUE = "dotnet"
MAX_REQUEST_BODY = 64 * 1024


class ApiProblem(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class InspectionHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        address: tuple[str, int],
        runtime_service: InspectionRuntimeService,
    ) -> None:
        self.runtime_service = runtime_service
        self._shutdown_requested = threading.Event()
        super().__init__(address, InspectionHttpHandler)

    def request_shutdown(self) -> None:
        if self._shutdown_requested.is_set():
            return
        self._shutdown_requested.set()
        threading.Thread(
            target=self.shutdown,
            name="tongxun-http-shutdown",
            daemon=True,
        ).start()


class InspectionHttpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TongxunInspection/1.0"

    @property
    def inspection_server(self) -> InspectionHttpServer:
        return self.server  # type: ignore[return-value]

    @property
    def runtime_service(self) -> InspectionRuntimeService:
        return self.inspection_server.runtime_service

    def log_message(self, format: str, *args: object) -> None:
        if self.command == "POST" and urlsplit(self.path).path == "/api/v1/events/clear":
            return
        LOGGER.info("HTTP %s - %s", self.client_address[0], format % args)

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, POST, PUT, OPTIONS")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _handle(self, method: str) -> None:
        try:
            if method in {"POST", "PUT"}:
                self._require_dotnet_client()
            parsed = urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if method == "GET" and path.startswith("/api/v1/images/"):
                self._serve_image(unquote(path.removeprefix("/api/v1/images/")))
                return
            status, data, shutdown_after = self._dispatch(
                method,
                path,
                parse_qs(parsed.query, keep_blank_values=True),
            )
            self._write_json(status, True, data=data)
            if shutdown_after:
                self.inspection_server.request_shutdown()
        except ApiProblem as exc:
            self._write_json(
                exc.status,
                False,
                error={"code": exc.code, "message": exc.message},
            )
        except ServiceConflict as exc:
            self._write_json(
                HTTPStatus.CONFLICT,
                False,
                error={"code": "CONFLICT", "message": str(exc)},
            )
        except ServiceClosed as exc:
            self._write_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                False,
                error={"code": "SERVICE_CLOSED", "message": str(exc)},
            )
        except ValueError as exc:
            self._write_json(
                HTTPStatus.BAD_REQUEST,
                False,
                error={"code": "INVALID_REQUEST", "message": str(exc)},
            )
        except KeyError as exc:
            self._write_json(
                HTTPStatus.NOT_FOUND,
                False,
                error={"code": "NOT_FOUND", "message": f"未找到：{exc.args[0]}"},
            )
        except FileNotFoundError as exc:
            self._write_json(
                HTTPStatus.NOT_FOUND,
                False,
                error={"code": "IMAGE_NOT_FOUND", "message": str(exc)},
            )
        except Exception as exc:
            LOGGER.exception("HTTP接口处理失败：%s %s", method, self.path)
            self._write_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                False,
                error={
                    "code": "INTERNAL_ERROR",
                    "message": f"后台服务内部错误：{type(exc).__name__}：{exc}",
                },
            )

    def _dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
    ) -> tuple[int, dict[str, Any], bool]:
        if method == "GET" and path == "/api/v1/health":
            return HTTPStatus.OK, self.runtime_service.health(), False
        if method == "GET" and path == "/api/v1/status":
            return HTTPStatus.OK, self.runtime_service.status(), False
        if method == "GET" and path == "/api/v1/settings":
            return HTTPStatus.OK, self.runtime_service.settings(), False
        if method == "GET" and path == "/api/v1/events":
            after = self._query_integer(query, "after", 0)
            timeout_ms = self._query_integer(query, "timeoutMs", 0)
            limit = self._query_integer(query, "limit", 100)
            return (
                HTTPStatus.OK,
                self.runtime_service.events_after(
                    after, timeout_ms=timeout_ms, limit=limit
                ),
                False,
            )
        if method == "GET" and path == "/api/v1/results/latest":
            station = self._query_required(query, "station")
            return HTTPStatus.OK, self.runtime_service.latest_result(station), False

        if method == "POST" and path == "/api/v1/runtime/start":
            result = self.runtime_service.start_runtime()
            status = HTTPStatus.ACCEPTED if result["accepted"] else HTTPStatus.OK
            return status, result, False
        if method == "POST" and path == "/api/v1/runtime/stop":
            return HTTPStatus.OK, self.runtime_service.stop_runtime(), False
        if method == "POST" and path == "/api/v1/events/clear":
            return HTTPStatus.OK, self.runtime_service.clear_events(), False
        if method == "POST" and path == "/api/v1/stations/S1/trigger":
            body = self._read_json_body(allow_empty=True)
            algorithm = str(body.get("algorithm") or "config1")
            self.runtime_service.trigger_station1(algorithm)
            return HTTPStatus.ACCEPTED, {"accepted": True, "station": "S1", "algorithm": algorithm}, False
        if method == "POST" and path == "/api/v1/stations/S2/trigger":
            body = self._read_json_body(allow_empty=True)
            algorithm = str(body.get("algorithm") or "config1")
            self.runtime_service.trigger_station2(algorithm)
            return HTTPStatus.ACCEPTED, {"accepted": True, "station": "S2", "algorithm": algorithm}, False
        if method == "POST" and path == "/api/v1/stations/S1/reconnect":
            self.runtime_service.reconnect_station1()
            return HTTPStatus.ACCEPTED, {"accepted": True, "station": "S1"}, False
        if method == "POST" and path == "/api/v1/service/shutdown":
            return HTTPStatus.ACCEPTED, {"accepted": True}, True

        if method == "PUT" and path == "/api/v1/product-type":
            body = self._read_json_body()
            return (
                HTTPStatus.OK,
                self.runtime_service.set_product_type(str(body.get("productType", ""))),
                False,
            )
        if method == "PUT" and path == "/api/v1/settings":
            return (
                HTTPStatus.OK,
                self.runtime_service.update_settings(self._read_json_body()),
                False,
            )

        raise ApiProblem(
            HTTPStatus.NOT_FOUND,
            "ROUTE_NOT_FOUND",
            f"接口不存在：{method} {path}",
        )

    def _require_dotnet_client(self) -> None:
        if self.headers.get(CLIENT_HEADER) != CLIENT_HEADER_VALUE:
            raise ApiProblem(
                HTTPStatus.FORBIDDEN,
                "CLIENT_HEADER_REQUIRED",
                f"控制请求必须携带请求头 {CLIENT_HEADER}: {CLIENT_HEADER_VALUE}",
            )

    def _read_json_body(self, *, allow_empty: bool = False) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise ApiProblem(
                HTTPStatus.LENGTH_REQUIRED,
                "CONTENT_LENGTH_REQUIRED",
                "请求必须包含Content-Length",
            )
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ApiProblem(
                HTTPStatus.BAD_REQUEST,
                "INVALID_CONTENT_LENGTH",
                "Content-Length无效",
            ) from exc
        if length < 0 or length > MAX_REQUEST_BODY:
            raise ApiProblem(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "REQUEST_TOO_LARGE",
                "JSON请求体不能超过64 KB",
            )
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if allow_empty and length == 0 and not content_type:
            return {}
        if content_type != "application/json":
            raise ApiProblem(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "JSON_REQUIRED",
                "请求体必须使用application/json",
            )
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiProblem(
                HTTPStatus.BAD_REQUEST,
                "INVALID_JSON",
                f"JSON请求体无效：{exc}",
            ) from exc
        if not isinstance(value, dict):
            raise ApiProblem(
                HTTPStatus.BAD_REQUEST,
                "JSON_OBJECT_REQUIRED",
                "JSON顶层必须是对象",
            )
        return value

    @staticmethod
    def _query_required(query: dict[str, list[str]], name: str) -> str:
        values = query.get(name)
        if not values or not values[0].strip():
            raise ValueError(f"缺少查询参数{name}")
        return values[0].strip()

    @classmethod
    def _query_integer(
        cls, query: dict[str, list[str]], name: str, default: int
    ) -> int:
        values = query.get(name)
        if not values:
            return default
        try:
            return int(values[0])
        except ValueError as exc:
            raise ValueError(f"查询参数{name}必须是整数") from exc

    def _serve_image(self, task_id: str) -> None:
        if not task_id or "/" in task_id or "\\" in task_id:
            raise ValueError("task_id无效")
        path = self.runtime_service.image_path(task_id)
        content = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(content)
        self.close_connection = True

    def _write_json(
        self,
        status: int,
        ok: bool,
        *,
        data: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {"apiVersion": API_VERSION, "ok": ok}
        if ok:
            payload["data"] = data or {}
        else:
            payload["error"] = error or {
                "code": "UNKNOWN_ERROR",
                "message": "未知错误",
            }
        content = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(content)
        self.close_connection = True


def create_http_server(
    runtime_service: InspectionRuntimeService,
    host: str,
    port: int,
) -> InspectionHttpServer:
    if host != "127.0.0.1":
        raise ValueError("HTTP服务只允许绑定127.0.0.1")
    return InspectionHttpServer((host, port), runtime_service)
