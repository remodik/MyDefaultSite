from datetime import timedelta
from typing import Any

from core.time import utc_now
from fastapi import WebSocket

CHAT_WS_RATE_LIMIT_COUNT = 10
CHAT_WS_RATE_LIMIT_WINDOW_SECONDS = 10


class ConnectionManager:
    def __init__(self):
        self.active_connections: list[dict[str, Any]] = []

    async def connect(self, websocket: WebSocket, user_id: str, username: str) -> None:
        self.active_connections.append({
            "websocket": websocket,
            "user_id": user_id,
            "username": username,
            "message_times": [],
        })

    def disconnect(self, websocket: WebSocket) -> str | None:
        username = None
        for conn in self.active_connections:
            if conn["websocket"] == websocket:
                username = conn["username"]
                break
        self.active_connections = [conn for conn in self.active_connections if conn["websocket"] != websocket]
        return username

    async def broadcast(self, message: dict) -> None:
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection["websocket"].send_json(message)
            except Exception:
                disconnected.append(connection["websocket"])

        for ws in disconnected:
            self.disconnect(ws)

    def online_user_ids(self) -> set[str]:
        return {conn["user_id"] for conn in self.active_connections}

    def check_and_record_rate_limit(self, websocket: WebSocket) -> bool:
        """Простой sliding-window лимитер на соединение. True — сообщение разрешено."""
        now = utc_now()
        for conn in self.active_connections:
            if conn["websocket"] != websocket:
                continue
            window_start = now - timedelta(seconds=CHAT_WS_RATE_LIMIT_WINDOW_SECONDS)
            recent = [ts for ts in conn["message_times"] if ts > window_start]
            if len(recent) >= CHAT_WS_RATE_LIMIT_COUNT:
                conn["message_times"] = recent
                return False
            recent.append(now)
            conn["message_times"] = recent
            return True
        return True


manager = ConnectionManager()
