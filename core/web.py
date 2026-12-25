"""HTTP adapter for the AI News service."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import urlparse

from . import config, db, feeds, llm, notify
from . import digest as news
from . import service

ROOT = Path(__file__).resolve().parents[1]


def _json(handler, value, status=200):
    body = json.dumps(value, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _dashboard():
    return """<!doctype html><meta charset=utf-8><title>AI 前沿简报服务</title>
<style>body{font:15px system-ui;max-width:980px;margin:32px auto;padding:0 16px;color:#17202a}button{padding:9px 14px;margin-right:8px;cursor:pointer}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}.card{border:1px solid #dfe5eb;padding:14px;border-radius:10px}pre{background:#f5f7f9;padding:12px;white-space:pre-wrap;border-radius:8px}</style>
<h1>AI 前沿简报服务</h1><p>新闻源、模型和通知渠道均由 config.json 配置。</p>
<div class=grid><div class=card><b>当前期号</b><div id=date></div></div><div class=card><b>模型</b><div id=model></div></div><div class=card><b>调度</b><div id=schedule></div></div><div class=card><b>通知</b><div id=notify></div></div></div><p><button onclick="run('/api/generate')">生成草稿</button><button onclick="run('/api/publish')">生成并发布</button><a href="/reader" style="margin-left:10px">阅读归档</a></p><pre id=out></pre><h2>最近任务</h2><div id=jobs></div>
<script>async function load(){let x=await (await fetch('/api/status')).json();date.textContent=x.issue_date;model.textContent=x.model||'未配置';schedule.textContent=[x.schedule.enabled?'':'未启用',x.schedule.mode==='evening'?'':'早报 '+x.schedule.morning_time,x.schedule.mode==='morning'?'':'晚报 '+x.schedule.evening_time,x.schedule.timezone].filter(Boolean).join(' · ');notify.textContent=x.notifications.enabled?'已启用':'未启用';let j=await (await fetch('/api/jobs')).json();jobs.innerHTML=j.jobs.map(x=>`<div class=card>#${x.id} ${x.issue_date} · ${x.status} · ${x.item_count} 条 · ${x.created_at}</div>`).join('')||'暂无任务'}async function run(path){out.textContent='处理中...';let r=await fetch(path,{method:'POST'});out.textContent=JSON.stringify(await r.json(),null,2);load()}load()</script>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ainews/1.0"
    def log_message(self, fmt, *args):
        return
    def _authorized(self):
        token = llm.load_settings().auth_token
        return not token or self.headers.get("Authorization") == "Bearer " + token
    def _body_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length > 64 * 1024:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("请求体须为 JSON 对象")
        return value
    def do_GET(self):
        path = urlparse(self.path).path
        if not self._authorized():
            return _json(self, {"error": "未授权"}, 401)
        if path in ("/", "/dashboard"):
            body = _dashboard().encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if path == "/reader":
            body = (ROOT / "index.html").read_bytes()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if path == "/api/status":
            settings = llm.load_settings()
            return _json(self, {"ready": bool(settings.api_key), "model": settings.model if settings.api_key else "",
                                "issue_date": news.Schedule(settings).latest(datetime.now(news.CN)).key,
                                "db": str(db.DB_PATH), "news_sources": len(settings.news_sources) or len(settings.rss_urls) or len(feeds.DEFAULT_RSS_URLS),
                                "schedule": {"enabled": settings.schedule_enabled, "time": settings.schedule_time, "mode": settings.schedule_mode, "morning_time": settings.schedule_time, "evening_time": settings.schedule_evening_time, "timezone": settings.schedule_timezone, "publish": settings.schedule_publish},
                                "notifications": notify.check(ROOT)})
        if path == "/api/jobs":
            return _json(self, {"jobs": db.recent_jobs()})
        if path == "/api/issues":
            return _json(self, {"issues": db.recent_issues(2)})
        if path == "/api/sources":
            return _json(self, {"sources": config.source_configs(ROOT)})
        return _json(self, {"error": "未找到"}, 404)
    def do_POST(self):
        path = urlparse(self.path).path
        if not self._authorized():
            return _json(self, {"error": "未授权"}, 401)
        if path == "/api/sources":
            try:
                return _json(self, {"source": config.add_news_source(self._body_json(), ROOT)}, 201)
            except Exception as exc:
                return _json(self, {"error": str(exc)}, 400)
        if path not in ("/api/generate", "/api/publish"):
            return _json(self, {"error": "未找到"}, 404)
        try:
            return _json(self, service.generate(path.endswith("publish")))
        except Exception as exc:
            return _json(self, {"error": str(exc)}, 400)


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
    synced = db.sync_issues(news.load_issues(), limit=2, before=news.Schedule(settings).latest(datetime.now(news.CN)).key)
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
