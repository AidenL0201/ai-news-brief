"""HTTP adapter for the AI News service."""
from __future__ import annotations

from datetime import datetime
import json
import hmac
from http.cookies import SimpleCookie, CookieError
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import parse_qs, urlparse

from . import admin, config, db, llm, notify
from . import digest as news
from . import service, trending

ROOT = Path(__file__).resolve().parents[1]


TEMPLATES = Path(__file__).parent / "templates"


class Handler(BaseHTTPRequestHandler):
    server_version = "ainews/1.0"

    def log_message(self, fmt, *args):
        return

    def _send(self, body, mime, status=200, **headers):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=200, **headers):
        self._send(json.dumps(value, ensure_ascii=False).encode(), "application/json", status, **headers)

    def _token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return cookies["ainews_admin"].value if "ainews_admin" in cookies else ""

    def _cookie(self, token):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        age = admin.TTL if token else 0
        return {"Set-Cookie": f"ainews_admin={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{secure}"}

    def _bearer(self):
        token = llm.load_settings().auth_token
        return bool(token) and hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                                   ("Bearer " + token).encode())

    def _service_info(self, path):
        if path == "/api/jobs":
            jobs = db.recent_jobs()
            for job in jobs:
                job.pop("error", None)  # Provider errors can contain credentials.
            return {"jobs": jobs}
        if path == "/api/issues":
            return {"issues": db.recent_issues(2)}
        if path == "/api/sources":
            return {"sources": config.source_configs(ROOT)}
        settings = llm.load_settings()
        if path == "/api/pool":
            batches = db.recent_source_pools()
            selected = parse_qs(urlparse(self.path).query).get("id", [None])[0]
            key = news.Schedule(settings).latest(datetime.now(news.CN)).key
            if selected is None:
                selected = next((b["id"] for b in batches if b["issue_key"] == key), None)
            batch = db.source_pool(int(selected)) if selected is not None else None
            if batch:
                decisions = db.pool_decisions(batch["id"])
                for entry in batch["entries"]:
                    if entry["url"] in decisions:
                        entry["decision"] = decisions[entry["url"]]
            return {"batches": batches, "batch": batch}
        count = len(settings.active_sources())
        schedule = admin.view(ROOT)["schedule"]
        return dict(ready=bool(settings.api_key), model=settings.model if settings.api_key else "",
                    issue_date=news.Schedule(settings).latest(datetime.now(news.CN)).key,
                    news_sources=count, source_pool=dict(enabled=settings.source_pool_enabled),
                    schedule=dict(schedule, time=settings.schedule_time),
                    notifications=notify.check(ROOT))

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/reader"):
            return self._send((ROOT / "index.html").read_bytes(), "text/html")
        if path == "/api/trending":
            try:
                # Read cached public fields only. Network refresh requires admin access.
                return self._json({"boards": trending.public_boards(llm.load_settings())})
            except (OSError, ValueError, TypeError):
                return self._json({"error": "无法加载热榜"}, 500)
        if path.startswith("/daily/"):
            candidate = (ROOT / path.lstrip("/")).resolve()
            if ROOT / "daily" in candidate.parents and candidate.is_file() and candidate.suffix == ".md":
                return self._send(candidate.read_bytes(), "text/markdown")
        if path in ("/api/status", "/api/jobs", "/api/issues", "/api/sources", "/api/pool"):
            try:
                if not (admin.authenticated(ROOT, self._token()) or self._bearer()):
                    return self._json({"error": "未授权"}, 401)
                return self._json(self._service_info(path))
            except (OSError, ValueError, KeyError, TypeError, OverflowError):
                if path == "/api/pool":
                    return self._json({"error": "无法读取采集批次"}, 400)
                return self._json({"error": "无法加载服务状态"}, 500)
        if path in ("/dashboard", "/admin", "/admin/", "/admin/login", "/api/admin/config"):
            try:
                logged_in = admin.authenticated(ROOT, self._token())
                if path == "/api/admin/config":
                    if not logged_in:
                        return self._json({"error": "请重新登录"}, 401)
                    return self._json(admin.view(ROOT))
                if not logged_in and path != "/admin/login":
                    return self._send(b"", "text/plain", 303, Location="/admin/login")
                page = "admin.html" if logged_in else "login.html"
                if path == "/dashboard":
                    page = (TEMPLATES / "dashboard.html").read_text(encoding="utf-8")
                    return self._send(news.with_trending_view(page).encode(), "text/html")
                return self._send((TEMPLATES / page).read_bytes(), "text/html")
            except (OSError, ValueError, KeyError, TypeError):
                return self._json({"error": "无法加载，请检查本机配置文件"}, 500)
        self._json({"error": "未找到"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        tasks = ("/api/generate", "/api/publish", "/api/pool/collect", "/api/pool/compose", "/api/pool/select", "/api/trending/refresh")
        service_api = path in tasks or path == "/api/sources"
        if not service_api and path not in ("/api/admin/login", "/api/admin/logout", "/api/admin/config", "/api/admin/preview"):
            return self._json({"error": "未找到"}, 404)
        # Custom header requires a preflight for cross-origin JS. No CORS is allowed.
        bearer = service_api and self._bearer()
        if not bearer and (self.headers.get("X-Ainews-Admin") != "1" or
                self.headers.get_content_type() != "application/json" or
                self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            return self._json({"error": "请求来源或格式不正确"}, 403)
        try:
            token = self._token()
            if not bearer and path != "/api/admin/login" and not admin.authenticated(ROOT, token):
                return self._json({"error": "请重新登录"}, 401)
            if path in tasks:
                try:
                    if path == "/api/trending/refresh":
                        result = service.refresh_trending()
                    elif path == "/api/pool/collect":
                        result = service.collect()
                    elif path in ("/api/pool/compose", "/api/pool/select"):
                        length = int(self.headers.get("Content-Length", "0"))
                        if not 0 < length <= 2048:
                            raise service.PoolError("请指定采集批次")
                        body = json.loads(self.rfile.read(length).decode())
                        batch_id = body.get("batch_id") if isinstance(body, dict) else None
                        if type(batch_id) is not int or not 0 < batch_id < 2**63:
                            raise service.PoolError("请选择有效的采集批次")
                        result = service.compose_batch(batch_id)
                    else:
                        result = service.generate(path == "/api/publish")
                except service.PoolError as exc:
                    return self._json({"error": str(exc)}, 400)
                except Exception:
                    return self._json({"error": "任务失败，请在服务端检查任务记录"}, 400)
                return self._json(result)
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 262144:
                raise admin.Invalid("请求体为空或超过 256 KB")
            data = json.loads(self.rfile.read(length).decode())
            if not isinstance(data, dict):
                raise admin.Invalid("请求须为 JSON 对象")
            if path == "/api/sources":
                return self._json({"source": admin.add_source(ROOT, data)}, 201)
            if path == "/api/admin/login":
                new = admin.login(ROOT, self.client_address[0], data["user"], data["password"])
                if new is None:
                    return self._json({"error": "尝试过多，请 5 分钟后重试"}, 429)
                if not new:
                    return self._json({"error": "账号或密码错误，或尚未设置管理员"}, 401)
                admin.logout(token)
                return self._json({"ok": True}, **self._cookie(new))
            if path == "/api/admin/logout":
                admin.logout(token)
                return self._json({"ok": True}, **self._cookie(""))
            if path == "/api/admin/preview":
                try:
                    return self._json(service.preview_now(data.get("edition", "auto")))
                except service.PoolError as exc:
                    return self._json({"error": str(exc)}, 400)
            return self._json(admin.save(ROOT, data))
        except admin.Invalid as exc:
            self._json({"error": str(exc)}, 400)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            self._json({"error": "请检查配置字段及格式"}, 400)
        except OSError:
            self._json({"error": "无法读写配置，请检查文件权限"}, 500)


def _scheduler(stop: Event):
    while not stop.is_set():
        try:
            service.scheduled_once()
        except Exception as exc:
            print(f"scheduler error: {exc}", flush=True)
        stop.wait(20)


def serve():
    db.init()
    settings = llm.load_settings()
    issues = news.load_issues()
    if not (ROOT / "index.html").is_file():
        news.rebuild(issues)
    synced = db.sync_issues(issues, limit=2, before=news.Schedule(settings).latest(datetime.now(news.CN)).key)
    if synced:
        print(f"SQLite synced issues: {', '.join(synced)}", flush=True)
    server = ThreadingHTTPServer((settings.host, settings.port), Handler)
    stop = Event()
    worker = Thread(target=_scheduler, args=(stop,), name="ainews-scheduler", daemon=True)
    worker.start()
    print(f"AI news service listening on http://{settings.host}:{settings.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set(); server.server_close()

if __name__ == "__main__":
    serve()
