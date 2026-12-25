"""Centralized application configuration."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config.json"


@dataclass(frozen=True)
class Settings:
    api_key: str
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    timeout: int = 120
    rss_urls: tuple[str, ...] = ()
    news_sources: tuple[dict, ...] = ()
    sources_explicit: bool = False
    host: str = "127.0.0.1"
    port: int = 8080
    auth_token: str = ""
    schedule_enabled: bool = False
    schedule_time: str = "08:00"
    schedule_evening_time: str = "18:00"
    schedule_mode: str = "morning"
    legacy_schedule: bool = False
    schedule_timezone: str = "Asia/Shanghai"
    schedule_publish: bool = True


def _as_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    if type(value) is bool:
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "1", "yes", "on"}:
        return True
    if isinstance(value, str) and value.strip().lower() in {"false", "0", "no", "off"}:
        return False
    raise ValueError("布尔配置项必须是 true 或 false")


def _read_config() -> dict:
    return read_config()


def load_settings() -> Settings:
    return parse_settings(_read_config())


def parse_settings(cfg: dict) -> Settings:
    api_key = str(cfg.get("api_key") or os.getenv("AI_NEWS_API_KEY") or "").strip()
    base_url = str(cfg.get("base_url") or os.getenv("AI_NEWS_BASE_URL") or Settings.base_url).rstrip("/")
    model = str(cfg.get("model") or os.getenv("AI_NEWS_MODEL") or Settings.model).strip()
    raw_sources = cfg.get("news_sources")
    sources = []
    if isinstance(raw_sources, list):
        for source in raw_sources:
            if isinstance(source, dict) and source.get("url") and _as_bool(source.get("enabled", True), True):
                sources.append({"id": str(source.get("id") or source["url"]), "name": str(source.get("name") or source["url"]), "url": str(source["url"])})
    rss = cfg.get("rss_urls") or os.getenv("AI_NEWS_RSS_URLS", "")
    if isinstance(rss, str):
        rss_urls = tuple(x.strip() for x in rss.splitlines() if x.strip())
    else:
        rss_urls = tuple(str(x).strip() for x in rss if str(x).strip())
    schedule = cfg.get("schedule") if isinstance(cfg.get("schedule"), dict) else {}
    return Settings(
        api_key=api_key,
        base_url=base_url,
        model=model,
        timeout=int(cfg.get("timeout") or os.getenv("AI_NEWS_TIMEOUT", 120)),
        rss_urls=rss_urls,
        news_sources=tuple(sources),
        sources_explicit=isinstance(raw_sources, list),
        host=str(cfg.get("host") or os.getenv("AI_NEWS_HOST", "127.0.0.1")),
        port=int(cfg.get("port") or os.getenv("AI_NEWS_PORT", 8080)),
        auth_token=str(cfg.get("auth_token") or os.getenv("AI_NEWS_AUTH_TOKEN", "")),
        schedule_enabled=_as_bool(schedule.get("enabled", os.getenv("AI_NEWS_SCHEDULE_ENABLED", "false").lower() == "true")),
        schedule_time=str(schedule.get("morning_time", schedule.get("time", os.getenv("AI_NEWS_SCHEDULE_TIME", "08:00")))),
        schedule_evening_time=str(schedule.get("evening_time", "18:00")),
        schedule_mode=str(schedule.get("mode", "morning")),
        legacy_schedule="morning_time" not in schedule and ("time" in schedule or "AI_NEWS_SCHEDULE_TIME" in os.environ),
        schedule_timezone=str(schedule.get("timezone") or os.getenv("AI_NEWS_SCHEDULE_TIMEZONE", "Asia/Shanghai")),
        schedule_publish=_as_bool(schedule.get("publish", True), True),
    )



def read_config(root: Path | None = None) -> dict:
    path = (root or ROOT) / "config.json"
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"config.json 无法读取: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("config.json 须为 JSON 对象")
    return value


def source_configs(root: Path | None = None) -> list[dict]:
    cfg = read_config(root)
    raw = cfg.get("news_sources", [])
    if not isinstance(raw, list):
        raise ValueError("news_sources 须为数组")
    return [dict(item) for item in raw if isinstance(item, dict)]


def add_news_source(source: dict, root: Path | None = None) -> dict:
    root = root or ROOT
    enabled = _as_bool(source.get("enabled", True), True)
    item = {"id": str(source.get("id", "")).strip(), "name": str(source.get("name", "")).strip(),
            "url": str(source.get("url", "")).strip(), "enabled": enabled}
    if not item["id"] or not item["name"]:
        raise ValueError("新闻源必须填写 id 和 name")
    parsed = urlsplit(item["url"])
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("新闻源 URL 必须是 HTTP 或 HTTPS 地址")
    cfg = read_config(root)
    raw = cfg.get("news_sources", [])
    if not isinstance(raw, list):
        raise ValueError("news_sources 须为数组")
    if any(isinstance(old, dict) and str(old.get("id")) == item["id"] for old in raw):
        raise ValueError(f"新闻源 id 已存在: {item['id']}")
    raw.append(item)
    cfg["news_sources"] = raw
    write_config(root, cfg)
    return item


def write_config(root: Path, cfg: dict):
    atomic_write(root / "config.json", json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")


def atomic_write(path: Path, data: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(data)
        temp = Path(handle.name)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
