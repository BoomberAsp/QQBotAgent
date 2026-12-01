"""Invitation state, browser sessions and isolated desktop-core processes."""
from __future__ import annotations

import asyncio
import fcntl
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import time

import httpx


TRIAL_COOKIE = "__Host-lucima-trial"
TRIAL_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,64}\Z")
TRIAL_GATE_TTL = 600
TRIAL_SESSION_TTL = 8 * 3600
RUNTIME_IDLE = 900
RUNTIME_LIMIT = 3
SLOT = re.compile(r"slot-([1-5])\Z")
FOR_BROWSERS = {"/api/activity/progress/cancel", "/api/abyss/cancel", "/api/guild/quests/cancel"}
LOCAL_POSTS = {"/api/preferences", "/api/config", "/api/diagnostics/runtime", "/api/equipment-fit/rank",
               "/api/encyclopedia/check", "/api/support/favorite", "/api/support/unfavorite",
               "/api/arena/config", "/api/abyss/config"} | FOR_BROWSERS
CONFIRMATIONS = {
    "/api/tasks/auto": "执行选中的自动任务", "/api/tasks/run": "执行选中的游戏任务",
    "/api/shop/reset": "刷新秘密商店及购买选定的普通目标", "/api/shop/buy": "购买所选秘密商店装备",
    "/api/star-source/refresh": "免费刷新星源商店", "/api/star-source/buy": "购买星源装备，每件 5 个彩虹星源",
    "/api/customized-equip/action": "执行指定的装备活动操作", "/api/store/buy": "购买选中的道具",
    "/api/sweep/run": "执行选中的关卡扫荡", "/api/activity/run": "执行选中的活动关卡",
    "/api/activity/progress/run": "自动推进选中的活动", "/api/activity/urgent/clear": "清理当前限时任务",
    "/api/abyss/run": "挑战所选虚构深渊关卡", "/api/abyss/rewards": "领取虚构深渊奖励",
    "/api/guild/action": "执行选中的佣兵团操作", "/api/guild/store/buy": "购买选中的团员商店道具",
    "/api/guild/quests/start": "执行选中的佣兵团周任务", "/api/toggles": "更新网页自动任务开关和参数",
    "/api/accounts/logout": "断开此账号的网页游戏连接",
}
ERROR_EXPIRED = "网页体验授权已失效，请返回体验入口。"


@dataclass
class Gate:
    invite: str
    expires: float
    browser: str = ""


@dataclass
class Session:
    owner: str
    invite: str
    expires: float


class Invitations:
    def __init__(self, vault):
        self.vault = vault
        self.db = vault.db
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS trial_invite (
                id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, note TEXT NOT NULL,
                created INTEGER NOT NULL, owner TEXT, used INTEGER, revoked INTEGER
            )""")
            self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS trial_active_owner
                ON trial_invite(owner) WHERE owner IS NOT NULL AND revoked IS NULL""")

    def create(self, note):
        key = secrets.token_urlsafe(24)
        invite_id = secrets.token_urlsafe(12)
        with self.db:
            self.db.execute("INSERT INTO trial_invite VALUES (?, ?, ?, ?, NULL, NULL, NULL)",
                            (invite_id, self.vault.index("trial-key:" + key), note, int(time.time())))
        return {"id": invite_id, "key": key}

    def entries(self):
        rows = self.db.execute("""SELECT id, note, created, used, revoked FROM trial_invite
                                  ORDER BY created DESC, rowid DESC LIMIT 200""")
        return [dict(zip(("id", "note", "created", "used", "revoked"), row)) for row in rows]

    def lookup(self, key):
        row = self.db.execute("SELECT id FROM trial_invite WHERE digest = ? AND revoked IS NULL",
                              (self.vault.index("trial-key:" + key),)).fetchone()
        return row[0] if row else ""

    def membership(self, owner):
        row = self.db.execute("SELECT id FROM trial_invite WHERE owner = ? AND revoked IS NULL", (owner,)).fetchone()
        return row[0] if row else ""

    def activate(self, invite, owner):
        existing = self.membership(owner)
        if existing:
            return existing
        if not invite:
            return ""
        with self.db:
            row = self.db.execute("""UPDATE trial_invite SET owner = ?, used = ?
                WHERE id = ? AND revoked IS NULL AND owner IS NULL
                RETURNING id""", (owner, int(time.time()), invite)).fetchone()
        return row[0] if row else ""

    def revoke(self, invite):
        with self.db:
            row = self.db.execute("""UPDATE trial_invite SET revoked = ? WHERE id = ? AND revoked IS NULL
                RETURNING owner""", (int(time.time()), invite)).fetchone()
        return row


@dataclass
class Runtime:
    process: asyncio.subprocess.Process
    key: str
    port: int
    touched: float
    users: int = 0
    permit: Path | None = None
    connections: dict[str, str] = field(default_factory=dict)


class Trial:
    def __init__(self, bridge, directory: Path, root: Path, python: str):
        self.bridge = bridge
        self.invites = Invitations(bridge.vault)
        self.directory = directory
        self.root = root
        self.python = python
        self.gates = {}
        self.sessions = {}
        self.attempts = {}
        self.runtimes = {}
        self.runtime_lock = asyncio.Lock()
        self.client = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(735, connect=5))
        self.confirmations = {}
        self.jobs = {}

    def session(self, token):
        session = self.sessions.get(token)
        if session and session.expires > time.monotonic() and self.invites.membership(session.owner) == session.invite:
            return session
        self.sessions.pop(token, None)
        return None

    def start(self, key, address):
        now = time.monotonic()
        expires, count = self.attempts.get(address, (now + 60, 0))
        if expires <= now:
            expires, count = now + 60, 0
        if count >= 10:
            return None, "验证过于频繁，请稍后再试。"
        if len(self.attempts) >= 1024:
            self.attempts = {key: item for key, item in self.attempts.items() if item[0] > now}
            if len(self.attempts) >= 1024 and address not in self.attempts:
                return None, "验证过于频繁，请稍后再试。"
        self.attempts[address] = (expires, count + 1)
        invite = self.invites.lookup(key) if key else ""
        if key and not invite:
            return None, "邀请码无效或已撤销。"
        self.gates = {token: gate for token, gate in self.gates.items() if gate.expires > now}
        if len(self.gates) >= 256:
            return None, "当前申请较多，请稍后再试。"
        token = secrets.token_urlsafe(32)
        self.gates[token] = Gate(invite, now + TRIAL_GATE_TTL)
        return token, ""

    def gate(self, token):
        gate = self.gates.get(token)
        return gate if gate and gate.expires > time.monotonic() else None

    def issue(self, owner, *, group):
        bridge = self.bridge
        bridge.prune()
        now = time.monotonic()
        active = [(key, ticket) for key, ticket in bridge.tickets.items()
                  if ticket.purpose == "trial" and not ticket.closed]
        if any(ticket.owner == owner and now - ticket.created < 10 for _, ticket in active):
            return {"message": "请使用刚发送的网页体验链接。"}
        if len(active) >= 256 and not any(ticket.owner == owner for _, ticket in active):
            return {"message": "当前申请较多，请稍后再试。"}
        from .service import REPLACED_LOGIN_LINK, Ticket, fingerprint

        bridge.drop_tickets(owner, REPLACED_LOGIN_LINK, purpose="trial")
        secret = secrets.token_urlsafe(32)
        bridge.tickets[fingerprint(secret)] = Ticket(owner, now, group=group, purpose="trial")
        return {"trial_url": bridge.public_origin + "/app/#" + secret}

    def slot(self, owner, value):
        if value is None or value == "":
            return self.bridge.accounts.active(owner)
        match = SLOT.fullmatch(value) if isinstance(value, str) else None
        if not match:
            return None
        position = int(match[1])
        return next((slot for slot in self.bridge.accounts.owners(owner)
                     if self.bridge.accounts.position_for(slot) == position), None)

    def account_rows(self, owner):
        result = []
        for slot in self.bridge.accounts.owners(owner):
            if not self.bridge.vault.record(slot):
                continue
            position = self.bridge.accounts.position_for(slot)
            result.append({"account": f"slot-{position}", "name": self.bridge.accounts.label(slot),
                           "hasToken": bool(self.bridge.auth_for(slot)), "online": False})
        return result

    async def stop(self, runtime):
        if runtime.permit:
            runtime.permit.unlink(missing_ok=True)
        if runtime.process.returncode is None:
            runtime.process.terminate()
            try:
                await asyncio.wait_for(runtime.process.wait(), 3)
            except asyncio.TimeoutError:
                runtime.process.kill()
                await runtime.process.wait()

    async def prune(self):
        now = time.monotonic()
        async with self.runtime_lock:
            for owner, runtime in tuple(self.runtimes.items()):
                revoked = not self.invites.membership(owner)
                if revoked and runtime.permit:
                    runtime.permit.unlink(missing_ok=True)
                invalid = False
                for selector, game in runtime.connections.items():
                    slot = self.slot(owner, selector)
                    binding = self.bridge.vault.record(slot) if slot else None
                    if not binding or binding[0] != game or not self.bridge.auth_for(slot):
                        invalid = True
                        break
                if invalid and runtime.permit:
                    runtime.permit.unlink(missing_ok=True)
                if runtime.users or not (revoked or invalid or now - runtime.touched >= RUNTIME_IDLE):
                    continue
                with (self.directory.parent / "game.lock").open("ab") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                    del self.runtimes[owner]
                    await self.stop(runtime)
        self.sessions = {key: row for key, row in self.sessions.items() if row.expires > now}
        self.confirmations = {key: row for key, row in self.confirmations.items() if row[0] > now}
        self.jobs = {key: row for key, row in self.jobs.items() if row["expires"] > now or not row["future"].done()}

    async def close(self):
        await self.client.aclose()
        for runtime in tuple(self.runtimes.values()):
            await self.stop(runtime)

    async def get_runtime(self, owner):
        async with self.runtime_lock:
            runtime = self.runtimes.get(owner)
            now = time.monotonic()
            if runtime and runtime.process.returncode is None:
                if runtime.users >= 8:
                    return None
                runtime.touched = now
                runtime.users += 1
                return runtime
            self.runtimes.pop(owner, None)
            if len(self.runtimes) >= RUNTIME_LIMIT:
                return None
            directory = self.directory / owner
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            key = secrets.token_urlsafe(32)
            env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR")
                   if name in os.environ}
            env.update(ARK_PLATFORM="linux", ARK_DATA_DIR=str(directory), PYTHONDONTWRITEBYTECODE="1")
            process = await asyncio.create_subprocess_exec(
                self.python, "-m", "backend.web_runtime", cwd=self.root, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            permit = directory / (".runtime-" + secrets.token_urlsafe(8))
            ready = False
            try:
                permit.touch(mode=0o600, exist_ok=False)
                base = "http://127.0.0.1:" + os.environ.get("LUCIMA_INTERNAL_PORT", "8092")
                process.stdin.write(json.dumps({"key": key, "gameLock": str(self.directory.parent / "game.lock"),
                                                "renewURL": base + "/internal/trial/renew",
                                                "permit": str(permit), "parent": os.getpid()}).encode() + b"\n")
                await process.stdin.drain()
                process.stdin.close()
                port = int(await asyncio.wait_for(process.stdout.readline(), 10))
                if not 1024 <= port <= 65535:
                    return None
                runtime = Runtime(process, key, port, now, users=1, permit=permit)
                self.runtimes[owner] = runtime
                ready = True
                return runtime
            except (ValueError, OSError, asyncio.TimeoutError):
                return None
            finally:
                if not ready:
                    await self.stop(Runtime(process, key, 0, now, permit=permit))

    async def call_runtime(self, runtime, request, *, timeout=None):
        options = {"timeout": timeout} if timeout else {}
        response = await self.client.post(f"http://127.0.0.1:{runtime.port}/rpc", json=request,
                                          headers={"Authorization": "Bearer " + runtime.key}, **options)
        return response.status_code, response.json()

    async def disconnect_game(self, auth):
        game = self.bridge.vault.index("game:" + auth["user_id"])
        for runtime in tuple(self.runtimes.values()):
            for selector, bound in tuple(runtime.connections.items()):
                if bound != game:
                    continue
                try:
                    status, _ = await self.call_runtime(runtime, {
                        "method": "POST", "path": "/control/disconnect", "body": {"account": selector},
                    }, timeout=8)
                except (httpx.HTTPError, ValueError):
                    status = 503
                if status != 200:
                    await self.stop(runtime)
                runtime.connections.pop(selector, None)

    async def remote(self, owner, request):
        runtime = await self.get_runtime(owner)
        if not runtime:
            return 429, {"detail": "体验席位正忙，请稍后再试。"}
        try:
            selector = request.get("body", {}).get("account") or request.get("query", {}).get("account")
            game = request.get("binding")
            if selector in runtime.connections and runtime.connections[selector] != game:
                return 409, {"detail": "当前账号绑定已变更，请从账号列表重新连接。"}
            status, response = await self.call_runtime(runtime, request)
            if status == 200 and request["path"] == "/api/connect":
                runtime.connections[selector] = game
            if status == 200 and request["path"] == "/api/accounts/logout":
                runtime.connections.pop(selector, None)
            return status, response
        except httpx.TimeoutException:
            await self.stop(runtime)
            return 503, {"detail": "网页版任务超时，请在游戏内检查结果后再试。"}
        except (httpx.HTTPError, ValueError):
            return 503, {"detail": "网页版任务中断，请检查回执后再试。"}
        finally:
            runtime.users -= 1
            runtime.touched = time.monotonic()
