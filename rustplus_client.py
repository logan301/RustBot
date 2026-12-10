"""Minimal Rust+ companion API client: WebSocket + protobuf, request/response by seq."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Awaitable, Callable

import websockets

from rustplus_proto import rustplus_pb2 as pb

log = logging.getLogger("rustplus")

# Request token costs (server enforces a per-player bucket: 25 tokens, +3/sec).
COSTS = {"getMap": 5, "sendTeamMessage": 2, "promoteToLeader": 1}


class RustPlusError(Exception):
    pass


class TokenBucket:
    def __init__(self, capacity: float = 24, refill: float = 2.8):
        self.capacity, self.refill = capacity, refill
        self.tokens, self.last = capacity, time.monotonic()
        self.lock = asyncio.Lock()

    async def take(self, n: float) -> None:
        async with self.lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.refill)
                self.last = now
                if self.tokens >= n:
                    self.tokens -= n
                    return
                await asyncio.sleep((n - self.tokens) / self.refill)


RELAY_HOST = "companion-rust.facepunch.com"
RELAY_SUBPROTOCOL = "rustplus.auth.v1"
RELAY_ORIGIN = "https://app.playrust.com"


def b64url(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def token_expiry(auth_token: str) -> float | None:
    """Rust+ auth token = base64(json{steamId, version, iss, exp}).signature -> exp (unix secs)."""
    try:
        part = auth_token.split(".")[0]
        data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return float(data["exp"])
    except Exception:
        return None


class RustPlusClient:
    def __init__(self, ip: str | None, port: int | None, player_id: int, player_token: int,
                 on_broadcast: Callable[[pb.AppBroadcast], Awaitable[None]] | None = None,
                 relay_id: str | None = None, auth_token: str | None = None):
        """Direct (ip/port) or, since Facepunch's Nov 2026 change, via their relay (relay_id + auth_token)."""
        self.relay_id, self.auth_token = relay_id, auth_token
        self.ip, self.port = ip, int(port) if port else None
        self.player_id, self.player_token = int(player_id), int(player_token)
        self.on_broadcast = on_broadcast
        self.ws = None
        self.seq = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.bucket = TokenBucket()
        self._reader: asyncio.Task | None = None
        self.connected = asyncio.Event()

    async def connect(self) -> None:
        if self.relay_id:
            if not self.auth_token:
                raise RustPlusError("relay connection needs the Rust+ auth token (run setup_pairing.py)")
            url = f"wss://{RELAY_HOST}/socket/{self.relay_id}?v={int(time.time() * 1000)}"
            self.ws = await websockets.connect(
                url, max_size=None, ping_interval=20, open_timeout=15, origin=RELAY_ORIGIN,
                subprotocols=[RELAY_SUBPROTOCOL, b64url(self.auth_token)])
            shown = f"Facepunch relay ({self.relay_id})"
        else:
            url = f"ws://{self.ip}:{self.port}"
            self.ws = await websockets.connect(url, max_size=None, ping_interval=20, open_timeout=15)
            shown = url
        self._reader = asyncio.create_task(self._read_loop())
        self.connected.set()
        log.info("Connected to %s", shown)

    async def close(self) -> None:
        self.connected.clear()
        if self.ws:
            await self.ws.close()
        if self._reader:
            self._reader.cancel()

    async def wait_closed(self) -> None:
        if self._reader:
            try:
                await self._reader
            except asyncio.CancelledError:
                pass

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                msg = pb.AppMessage()
                msg.ParseFromString(raw)
                if msg.HasField("response"):
                    fut = self.pending.pop(msg.response.seq, None)
                    if fut and not fut.done():
                        fut.set_result(msg.response)
                if msg.HasField("broadcast") and self.on_broadcast:
                    asyncio.create_task(self._safe_broadcast(msg.broadcast))
        except websockets.ConnectionClosed as e:
            log.warning("Connection closed: %s", e)
        finally:
            self.connected.clear()
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(RustPlusError("disconnected"))
            self.pending.clear()

    async def _safe_broadcast(self, b) -> None:
        try:
            await self.on_broadcast(b)
        except Exception:
            log.exception("broadcast handler failed")

    async def request(self, field: str, value=None, entity_id: int | None = None,
                      timeout: float = 15) -> pb.AppResponse:
        if not self.connected.is_set():
            raise RustPlusError("not connected")
        await self.bucket.take(COSTS.get(field, 1))
        self.seq += 1
        req = pb.AppRequest(seq=self.seq, playerId=self.player_id, playerToken=self.player_token)
        if entity_id is not None:
            req.entityId = int(entity_id)
        getattr(req, field).CopyFrom(value if value is not None else pb.AppEmpty())
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.seq] = fut
        await self.ws.send(req.SerializeToString())
        try:
            resp: pb.AppResponse = await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(req.seq, None)
        if resp.HasField("error"):
            raise RustPlusError(resp.error.error)
        return resp

    # --- convenience wrappers -------------------------------------------------
    async def get_info(self): return (await self.request("getInfo")).info
    async def get_time(self): return (await self.request("getTime")).time
    async def get_map(self): return (await self.request("getMap", timeout=60)).map
    async def get_team_info(self): return (await self.request("getTeamInfo")).teamInfo
    async def get_team_chat(self): return (await self.request("getTeamChat")).teamChat
    async def get_markers(self): return (await self.request("getMapMarkers")).mapMarkers
    async def get_entity_info(self, eid: int): return (await self.request("getEntityInfo", entity_id=eid)).entityInfo

    async def send_team_message(self, text: str) -> None:
        await self.request("sendTeamMessage", pb.AppSendMessage(message=text[:128]))

    async def set_entity_value(self, eid: int, value: bool) -> None:
        await self.request("setEntityValue", pb.AppSetEntityValue(value=value), entity_id=eid)

    async def promote_to_leader(self, steam_id: int) -> None:
        await self.request("promoteToLeader", pb.AppPromoteToLeader(steamId=int(steam_id)))

    async def camera_subscribe(self, camera_id: str, version: int = 1):
        req = pb.AppCameraSubscribe(cameraId=camera_id, version=version)
        return (await self.request("cameraSubscribe", req)).cameraSubscribeInfo

    async def camera_unsubscribe(self) -> None:
        await self.request("cameraUnsubscribe")

    async def check_subscription(self, eid: int) -> bool:
        return (await self.request("checkSubscription", entity_id=eid)).flag.value

    async def set_subscription(self, eid: int, value: bool) -> None:
        await self.request("setSubscription", pb.AppFlag(value=value), entity_id=eid)
