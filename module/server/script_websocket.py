# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import asyncio
from typing import Iterable

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from module.logger import logger

SEND_TIMEOUT_SECONDS = 5.0


class ScriptWSManager:

    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        if ws not in self.active_connections:
            self.active_connections.append(ws)

    async def disconnect(self, ws: WebSocket):
        # 关闭时移除 ws 对象，重复调用也应安全
        if ws in self.active_connections:
            self.active_connections.remove(ws)
        if ws.client_state == WebSocketState.DISCONNECTED:
            return
        try:
            await asyncio.wait_for(ws.close(), timeout=2.0)
        except (RuntimeError, WebSocketDisconnect, asyncio.TimeoutError):
            return
        except Exception as exc:
            logger.warning(f'WebSocket close error: {type(exc).__name__}: {exc}')
            return

    async def send_text(self, ws: WebSocket, message: str) -> bool:
        return await self._send(ws, ws.send_text, message)

    async def send_json(self, ws: WebSocket, data: dict) -> bool:
        return await self._send(ws, ws.send_json, data)

    async def broadcast(self, message: str):
        await self._broadcast(self.active_connections, lambda connection: connection.send_text(message))

    async def broadcast_state(self, data: dict):
        await self._broadcast(self.active_connections, lambda connection: connection.send_json(data))

    async def broadcast_log(self, log: str):
        await self._broadcast(self.active_connections, lambda connection: connection.send_text(log))

    async def _send(self, ws: WebSocket, sender, payload) -> bool:
        if ws.client_state == WebSocketState.DISCONNECTED:
            await self.disconnect(ws)
            return False
        try:
            await asyncio.wait_for(sender(payload), timeout=SEND_TIMEOUT_SECONDS)
            return True
        except (RuntimeError, WebSocketDisconnect):
            await self.disconnect(ws)
            return False
        except asyncio.TimeoutError:
            logger.warning('WebSocket send timed out; closing slow client')
            await self.disconnect(ws)
            return False
        except Exception as exc:
            logger.warning(f'WebSocket send error: {type(exc).__name__}: {exc}')
            await self.disconnect(ws)
            return False

    async def _broadcast(self, connections: Iterable[WebSocket], sender_factory) -> None:
        conns = list(connections)
        if not conns:
            return

        dead_connections: list[WebSocket] = []

        async def _send_one(connection: WebSocket) -> None:
            if connection.client_state == WebSocketState.DISCONNECTED:
                dead_connections.append(connection)
                return
            try:
                await asyncio.wait_for(sender_factory(connection), timeout=SEND_TIMEOUT_SECONDS)
            except (RuntimeError, WebSocketDisconnect):
                dead_connections.append(connection)
            except asyncio.TimeoutError:
                logger.warning('WebSocket broadcast timed out; disconnecting slow client')
                dead_connections.append(connection)
            except Exception as exc:
                logger.warning(f'WebSocket broadcast error: {type(exc).__name__}: {exc}')
                dead_connections.append(connection)

        await asyncio.gather(*(_send_one(c) for c in conns), return_exceptions=True)

        for connection in dead_connections:
            await self.disconnect(connection)
