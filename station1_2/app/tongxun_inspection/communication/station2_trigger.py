from __future__ import annotations

import socket
from collections.abc import Callable

from ..config import Station2NetworkTriggerConfig


class Station2TriggerError(RuntimeError):
    pass


class ScmvsTcpTrigger:
    def __init__(
        self,
        config: Station2NetworkTriggerConfig,
        socket_factory: Callable[..., socket.socket] = socket.create_connection,
    ) -> None:
        self._config = config
        self._socket_factory = socket_factory

    def check_ready(self) -> None:
        """Probe the SCMVS endpoint without sending a camera trigger.

        READY is only truthful when the endpoint accepts a connection.  The
        probe deliberately sends no payload, so it cannot cause an exposure.
        """
        client_socket: socket.socket | None = None
        try:
            client_socket = self._socket_factory(
                (self._config.host, self._config.port),
                self._config.connect_timeout_ms / 1000,
            )
        except OSError as exc:
            raise Station2TriggerError(
                f"station 2 SCMVS not ready: {exc}"
            ) from exc
        finally:
            if client_socket is not None:
                try:
                    client_socket.close()
                except OSError:
                    pass

    def send_trigger(self) -> None:
        payload = self._config.payload
        if self._config.append_newline:
            payload += "\n"

        client_socket: socket.socket | None = None
        operation_error: OSError | None = None
        try:
            client_socket = self._socket_factory(
                (self._config.host, self._config.port),
                self._config.connect_timeout_ms / 1000,
            )
            client_socket.settimeout(self._config.send_timeout_ms / 1000)
            client_socket.sendall(payload.encode("utf-8"))
        except OSError as exc:
            operation_error = exc
        finally:
            if client_socket is not None:
                try:
                    client_socket.close()
                except OSError as exc:
                    if operation_error is None:
                        raise Station2TriggerError(f"station 2 trigger failed: {exc}") from exc

        if operation_error is not None:
            raise Station2TriggerError(f"station 2 trigger failed: {operation_error}") from operation_error
