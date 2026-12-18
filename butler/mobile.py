"""手机 PWA 的本机接口。只监听回环地址，由 Tailscale Serve 提供 HTTPS。"""
from __future__ import annotations

import asyncio
from collections import deque, OrderedDict
from concurrent.futures import Future
import hashlib
import io
import json
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from aiohttp import web

from .paths import ROOT
from .logsetup import redact

MOBILE_PORT = 17653
WEB_DIR = ROOT / "mobile"


class MobileBridge:
    """HTTP 线程只投递请求；所有桌面操作由 Tk 主线程完成。"""
    def __init__(self, commands):
        self.commands = commands
        self._lock = threading.Lock()
        self._messages = deque(maxlen=120)
        self._next_id = 0
        self._assistant_id = None

    def note(self, role, text, append=False):
        text = redact(str(text))
        with self._lock:
            if append and self._assistant_id is not None and self._messages and self._messages[-1]["id"] == self._assistant_id:
                self._messages[-1]["text"] = (self._messages[-1]["text"] + text)[-40000:]
                return
            self._next_id += 1
            self._messages.append({"id": self._next_id, "role": role, "text": text[-40000:]})
            self._assistant_id = self._next_id if append else None

    def feed(self, event):
        kind = event.get("type")
        if kind == "work_ack":
            self.note("assistant", event.get("text", ""))
        elif kind == "assistant":
            self.note("assistant", event.get("text", ""), append=True)
        elif kind in ("error", "memory_notice"):
            self.note("system", event.get("message", "执行失败"))
        elif kind == "done":
            with self._lock:
                self._assistant_id = None

    def messages(self):
        with self._lock:
            return [dict(message) for message in self._messages]

    def clear(self):
        with self._lock:
            self._messages.clear()
            self._assistant_id = None

    async def call(self, action, payload=None):
        future = Future()
        self.commands.put({"source": "mobile", "action": action, "payload": payload or {}, "future": future})
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout=8)
        except asyncio.TimeoutError:
            future.cancel()
            raise web.HTTPServiceUnavailable(text="电脑暂未响应，请检查 Coco 是否仍在运行")


class MobileAuth:
    """配对码仅在内存；设备会话只保存哈希，且只写 settings.json。"""
    def __init__(self, path=None):
        self.path = Path(path) if path else ROOT / "settings.json"
        self._lock = threading.Lock()
        self._sessions = {}
        self._code = ""
        self._code_until = 0
        self._failures = {}
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("settings.json 必须是 JSON 对象")
            sessions = data.get("mobile_sessions", {})
            if isinstance(sessions, dict):
                self._sessions = {key: value for key, value in sessions.items()
                                  if isinstance(value, (int, float)) and value > time.time()}

    def _save(self):
        # 与桌面模型/主动联系设置共用锁，避免并发保存互相覆盖；手机接口不变。
        from .preferences import update_settings
        update_settings({"mobile_sessions": self._sessions}, self.path)

    def new_code(self):
        with self._lock:
            self._code = "%08d" % secrets.randbelow(100000000)
            self._code_until = time.time() + 300
            return self._code

    def pair(self, code, peer):
        with self._lock:
            now = time.time()
            self._failures = {key: value for key, value in self._failures.items() if value[1] > now}
            failures, until = self._failures.get(peer, (0, now + 300))
            if failures >= 5:
                raise web.HTTPTooManyRequests(text="配对尝试过多，请五分钟后再试")
            if not self._code or now >= self._code_until or not secrets.compare_digest(code, self._code):
                self._failures[peer] = (failures + 1, until)
                raise web.HTTPUnauthorized(text="配对码不正确或已过期，请在电脑设置中重新生成")
            token = secrets.token_urlsafe(32)
            previous = dict(self._sessions)
            self._sessions = {key: expiry for key, expiry in self._sessions.items() if expiry > now}
            if len(self._sessions) >= 8:
                oldest = min(self._sessions, key=self._sessions.get)
                self._sessions.pop(oldest)
            self._sessions[hashlib.sha256(token.encode()).hexdigest()] = now + 30 * 86400
            try:
                self._save()
            except Exception:
                self._sessions = previous
                raise
            self._code = ""
            self._code_until = 0
            return token

    def valid(self, token):
        if not isinstance(token, str) or len(token) > 200:
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            return self._sessions.get(digest, 0) > time.time()

    def revoke(self, token=None):
        with self._lock:
            previous = dict(self._sessions)
            if token is None:
                self._sessions.clear()
                self._code = ""
            else:
                self._sessions.pop(hashlib.sha256(token.encode()).hexdigest(), None)
            try:
                self._save()
            except Exception:
                self._sessions = previous
                raise


class MobileService:
    def __init__(self, bridge, recording_dir, port=MOBILE_PORT, auth=None, public_url="", media=None):
        self.bridge = bridge
        self.recording_dir = Path(recording_dir)
        self.port = int(port)
        self.auth = auth
        self.public_url = ""
        self.set_public_url(public_url)
        self._loop = None
        self._runner = None
        self._thread = None
        self._ready = threading.Event()
        self.running = False
        self.error = ""
        self.media = media
        self._message_requests = OrderedDict()

    def set_public_url(self, url):
        if url:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".ts.net") or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
                raise ValueError("手机地址必须是 Tailscale HTTPS 地址")
        self.public_url = url.rstrip("/")

    def create_app(self):
        if self.auth is None:
            self.auth = MobileAuth()

        @web.middleware
        async def boundary(request, handler):
            host = urlsplit("//" + request.host).hostname
            public = urlsplit(self.public_url)
            if host not in ("127.0.0.1", "localhost") and host != public.hostname:
                raise web.HTTPForbidden(text="连接地址未授权")
            if request.method not in ("GET", "HEAD"):
                origin = request.headers.get("Origin", "")
                local = {"http://127.0.0.1:%s" % request.url.port, "http://localhost:%s" % request.url.port}
                if origin not in local | ({self.public_url} if self.public_url else set()):
                    raise web.HTTPForbidden(text="请求来源未授权")
            try:
                if request.path.startswith("/api/") and request.path not in ("/api/pair", "/api/health"):
                    if not self.auth.valid(request.cookies.get("coco_session")):
                        raise web.HTTPUnauthorized(text="请先与电脑配对")
                response = await handler(request)
            except web.HTTPException as exc:
                response = web.Response(text=exc.text, status=exc.status, headers=exc.headers)
            except (OSError, ValueError, TypeError):
                response = web.json_response({"error": "操作失败，请检查电脑设置或重新连接"}, status=500)
            response.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                                     "X-Frame-Options": "DENY", "Cache-Control": "no-store",
                                     "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
            return response

        app = web.Application(middlewares=[boundary], client_max_size=6 * 1024 * 1024)
        app.router.add_get("/api/health", self._health)
        app.router.add_post("/api/pair", self._pair)
        app.router.add_get("/api/state", self._state)
        app.router.add_post("/api/message", self._message)
        app.router.add_post("/api/action", self._action)
        app.router.add_get("/api/sessions", self._sessions)
        app.router.add_get("/api/session", self._session)
        app.router.add_get("/api/learning", self._learning)
        app.router.add_get("/api/inner", self._inner)
        app.router.add_get("/api/personal-memory", self._personal_memory)
        app.router.add_get("/api/interaction", self._interaction)
        app.router.add_post("/api/voice/transcribe", self._transcribe)
        app.router.add_post("/api/voice/speak", self._speak)
        app.router.add_post("/api/logout", self._logout)
        app.router.add_get("/api/recordings", self._recordings)
        app.router.add_get("/api/recordings/{name}", self._download)
        app.router.add_get("/icons/{size}.png", self._icon)
        app.router.add_get("/{name:.*}", self._static)
        return app

    async def _health(self, request):
        return web.json_response({"available": True})

    async def _pair(self, request):
        data = await self._json(request)
        if not isinstance(data, dict) or not isinstance(data.get("code"), str) or not re.fullmatch(r"\d{8}", data["code"]):
            raise web.HTTPBadRequest(text="请输入八位配对码")
        token = self.auth.pair(data["code"], request.remote or "local")
        response = web.json_response({"paired": True})
        secure = request.headers.get("Origin", "").startswith("https://") or urlsplit("//" + request.host).hostname not in ("127.0.0.1", "localhost")
        response.set_cookie("coco_session", token, httponly=True, secure=secure, samesite="Strict", max_age=30 * 86400, path="/")
        return response

    async def _state(self, request):
        return web.json_response(await self.bridge.call("state"))

    async def _message(self, request):
        data = await self._json(request)
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 8000:
            raise web.HTTPBadRequest(text="消息不能为空，且不能超过八千字")
        payload = {"text": text.strip()}
        if data.get("session_id"):
            from .mobile_sessions import valid_session
            if not valid_session(data["session_id"]):
                raise web.HTTPBadRequest(text="会话编号无效")
            payload["session_id"] = data["session_id"]
        if data.get("question_id"):
            if not isinstance(data["question_id"], str) or len(data["question_id"]) > 100:
                raise web.HTTPBadRequest(text="问题编号无效")
            payload["question_id"] = data["question_id"]
        request_id = data.get("request_id")
        if request_id is not None:
            if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", request_id):
                raise web.HTTPBadRequest(text="消息编号无效")
            key = (hashlib.sha256(str(request.cookies.get("coco_session", "")).encode()).hexdigest(), request_id)
            digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            cached = self._message_requests.get(key)
            if cached and cached[0] != digest:
                raise web.HTTPConflict(text="消息编号已用于另一条消息")
            if cached is None:
                while len(self._message_requests) >= 128:
                    oldest = next(iter(self._message_requests))
                    if not self._message_requests[oldest][1].done():
                        raise web.HTTPTooManyRequests(text="消息仍在处理中，请稍后再试")
                    self._message_requests.pop(oldest)
                job = asyncio.create_task(self.bridge.call("message", payload))
                job.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
                self._message_requests[key] = (digest, job)
            result = await asyncio.shield(self._message_requests[key][1])
        else:
            result = await self.bridge.call("message", payload)
        return web.json_response(result, status=200 if result.get("ok") else 409)

    async def _action(self, request):
        data = await self._json(request)
        action = data.get("action") if isinstance(data, dict) else None
        if action not in {"abort", "stop_speech", "start_recording", "stop_recording", "new_session", "learning_decide", "learning_revise", "learning_archive", "learning_undo", "learning_enabled", "growth_options", "growth_decide", "growth_edit", "growth_undo", "growth_request", "interaction_save", "interaction_feedback", "interaction_undo", "interaction_quiet", "hold_set", "hold_finish", "personal_memory_save", "personal_memory_decide", "personal_memory_options", "personal_memory_search"}:
            raise web.HTTPBadRequest(text="不支持的操作")
        payload = {key: data[key] for key in ("session_id", "task_id", "id", "approve", "confirmed_core", "enabled", "options", "category", "note", "batch_id", "memory", "query", "operation", "expected_digest", "body", "scope", "condition", "valid_until", "review_at") if key in data}
        result = await self.bridge.call(action, payload or None)
        return web.json_response(result, status=200 if result.get("ok") else 409)

    async def _sessions(self, request):
        try:
            offset = int(request.query.get("offset", 0))
        except ValueError:
            raise web.HTTPBadRequest(text="分页参数无效")
        return web.json_response(await self.bridge.call("sessions", {"offset": max(0, min(offset, 2000))}))

    async def _session(self, request):
        from .mobile_sessions import valid_session
        session_id = request.query.get("id", "")
        if not valid_session(session_id):
            raise web.HTTPBadRequest(text="会话编号无效")
        payload = {"session_id": session_id}
        if "before" in request.query:
            try:
                payload["before"] = max(0, min(int(request.query["before"]), 50000))
            except ValueError:
                raise web.HTTPBadRequest(text="分页参数无效")
        result = await self.bridge.call("session", payload)
        return web.json_response(result, status=200 if result.get("ok", True) else 404)

    async def _interaction(self, request):
        return web.json_response(await self.bridge.call("interaction"))

    async def _learning(self, request):
        return web.json_response(await self.bridge.call("learning"))

    async def _inner(self, request):
        return web.json_response(await self.bridge.call("inner"))

    async def _personal_memory(self, request):
        try:
            offset = int(request.query.get("offset", "0"))
            if not 0 <= offset <= 100000:
                raise ValueError()
        except ValueError:
            raise web.HTTPBadRequest(text="分页参数无效") from None
        return web.json_response(await self.bridge.call("personal_memory", {
            "query": request.query.get("query", "")[:200], "status": request.query.get("status", ""),
            "offset": offset, "id": request.query.get("id", "")[:100]}))

    def _media(self):
        if self.media is None:
            from .mobile_media import MobileMedia
            self.media = MobileMedia()
        return self.media

    async def _transcribe(self, request):
        payload = await request.read()
        try:
            text = await self._media().transcribe(payload)
            return web.json_response({"text": text})
        except ValueError as exc:
            return web.json_response({"error": redact(str(exc))}, status=422)
        except Exception:
            return web.json_response({"error": "电脑语音识别暂不可用，请检查本地识别模型后重试"}, status=503)

    async def _speak(self, request):
        data = await self._json(request)
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1600:
            raise web.HTTPBadRequest(text="单次朗读需要1至1600字")
        try:
            audio = await self._media().synthesize(text)
            return web.Response(body=audio, content_type="audio/wav")
        except ValueError as exc:
            return web.json_response({"error": redact(str(exc))}, status=422)
        except Exception:
            return web.json_response({"error": "Coco 女声暂时未能生成，请检查电脑网络后重试"}, status=503)

    @staticmethod
    async def _json(request):
        try:
            payload = await request.read()
            if len(payload) > 20000:
                raise web.HTTPRequestEntityTooLarge(max_size=20000, actual_size=len(payload))
            return json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="请求内容不是有效的 JSON")

    async def _logout(self, request):
        self.auth.revoke(request.cookies.get("coco_session"))
        response = web.json_response({"ok": True})
        response.del_cookie("coco_session", path="/")
        return response

    async def _recordings(self, request):
        files = []
        if self.recording_dir.is_dir():
            paths = sorted(self.recording_dir.glob("screen-*.mp4"), key=lambda path: path.stat().st_mtime, reverse=True)
            for path in paths[:50]:
                if self._allowed_file(path.name):
                    stat = path.stat()
                    files.append({"name": path.name, "bytes": stat.st_size, "modified": stat.st_mtime})
        return web.json_response({"files": files})

    def _allowed_file(self, name):
        if not re.fullmatch(r"screen-\d{8}-\d{6}-[a-f0-9]{8}\.mp4", name):
            return False
        path = self.recording_dir / name
        return path.is_file() and not path.is_symlink() and path.resolve().parent == self.recording_dir.resolve()

    async def _download(self, request):
        name = request.match_info["name"]
        if not self._allowed_file(name):
            raise web.HTTPNotFound()
        return web.FileResponse(self.recording_dir / name, headers={"Content-Disposition": 'attachment; filename="%s"' % name})

    async def _icon(self, request):
        from PIL import Image
        size = request.match_info["size"]
        if size not in ("192", "512"):
            raise web.HTTPNotFound()
        image = Image.open(ROOT / "assets" / "coco-256.png").convert("RGBA")
        background = Image.new("RGBA", (int(size), int(size)), "#132e49")
        icon = image.resize((int(int(size) * 0.76),) * 2)
        offset = (int(size) - icon.width) // 2
        background.paste(icon, (offset, offset), icon)
        output = io.BytesIO()
        background.convert("RGB").save(output, format="PNG")
        return web.Response(body=output.getvalue(), content_type="image/png")

    async def _static(self, request):
        name = request.match_info["name"] or "index.html"
        if name not in {"index.html", "app.css", "app.js", "growth.js", "sw.js", "manifest.webmanifest"}:
            raise web.HTTPNotFound()
        path = WEB_DIR / name
        if not path.is_file():
            raise web.HTTPNotFound()
        content_type = {"js": "application/javascript", "css": "text/css", "webmanifest": "application/manifest+json", "html": "text/html"}[name.rsplit(".", 1)[-1]]
        return web.Response(body=path.read_bytes(), content_type=content_type)

    def start(self):
        if self.running:
            return True
        if self._thread is not None and self._thread.is_alive():
            return False
        self._ready.clear()
        self.error = ""

        def worker():
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)

            async def setup():
                self._runner = web.AppRunner(self.create_app(), access_log=None, shutdown_timeout=1)
                await self._runner.setup()
                site = web.TCPSite(self._runner, "127.0.0.1", self.port)
                await site.start()
                self.port = site._server.sockets[0].getsockname()[1]
                self.running = True

            try:
                self._loop.run_until_complete(setup())
                self._ready.set()
                self._loop.run_forever()
            except Exception as exc:  # noqa: BLE001
                self.error = type(exc).__name__
            finally:
                self.running = False
                self._ready.set()
                if self._runner is not None:
                    self._loop.run_until_complete(self._runner.cleanup())
                self._loop.close()

        self._thread = threading.Thread(target=worker, daemon=True, name="mobile-http")
        self._thread.start()
        self._ready.wait(3)
        return self.running

    def stop(self):
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=10)
