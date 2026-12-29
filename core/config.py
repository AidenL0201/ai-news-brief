"""Centralized application configuration."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from . import trending

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config.json"
DEFAULT_NEWS_SOURCES = tuple(json.loads(Path(__file__).with_name("sources.json").read_text(encoding="utf-8")))
SOURCE_KINDS = ("rss", "release", "github", trending.KIND, "json", "json_x", "x")
TIERS = ("official", "release", "priority_x", "curated_x", "analysis", "custom")
INTERESTS = ("Codex 和 AI 编程", "智能体与开发工具", "模型新能力和实际用法", "产品上线、价格和使用额度")
AVOID = ("日常闲聊和营销预告", "无实质变化的版本更新", "无产品进展的投融资消息")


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
    source_pool_enabled: bool = True
    source_pool_max_candidates: int = 80
    source_pool_default_max_items: int = 12
    selection_min_items: int = 1
    selection_target_items: int = 8
    selection_max_items: int = 15
    selection_prefer_tiers: tuple[str, ...] = TIERS
    selection_interests: tuple[str, ...] = INTERESTS
    selection_avoid: tuple[str, ...] = AVOID
    selection_min_score: int = 7
    selection_mode: str = "channels"

    def selection(self):
        return dict(mode=self.selection_mode, min_items=self.selection_min_items, target_items=self.selection_target_items,
                    max_items=self.selection_max_items, min_score=self.selection_min_score,
                    prefer_tiers=list(self.selection_prefer_tiers), interests=list(self.selection_interests),
                    avoid=list(self.selection_avoid))

    def active_sources(self):
        if self.sources_explicit or self.news_sources:
            return self.news_sources
        return _fallback_sources(self.rss_urls)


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


def _bounded_int(value, default: int, low: int, high: int) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _fallback_sources(urls):
    if urls:
        return tuple(dict(id=f"rss-{i}", name=urlsplit(url).hostname or f"RSS {i}", url=url, enabled=True)
                     for i, url in enumerate(urls, 1))
    return DEFAULT_NEWS_SOURCES


def _source_items(raw_sources):
    if raw_sources is None:
        return []
    if not isinstance(raw_sources, list):
        raise ValueError("新闻源须为数组")
    sources = []
    for i, source in enumerate(raw_sources, 1):
        if not isinstance(source, dict) or not isinstance(source.get("url"), str) or not source["url"].strip():
            raise ValueError(f"第 {i} 个来源缺少地址")
        item = trending.normalize(source) if trending.is_board(source) else dict(source)
        item["enabled"] = _as_bool(item.get("enabled"), True)
        item["id"] = str(item.get("id") or f"rss-{i}")
        item["name"] = str(item.get("name") or urlsplit(item["url"]).hostname or item["id"])
        sources.append(item)
    return sources


def _configured_sources(cfg):
    pool = cfg.get("source_pool", {})
    if not isinstance(pool, dict):
        raise ValueError("source_pool 须为对象")
    if "sources" in pool or "news_sources" in cfg:
        raw = pool.get("sources", cfg.get("news_sources"))
        if not isinstance(raw, list):
            raise ValueError("新闻源须为数组")
        return _source_items(raw)
    return None


def selection_list(values, key):
    if (not isinstance(values, (list, tuple)) or len(values) > 40 or
            any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 120 for v in values)):
        raise ValueError("选题偏好须为最多 40 项的文字列表，每项 1–120 字")
    cleaned = tuple(dict.fromkeys(v.strip() for v in values))
    if key == "prefer_tiers" and not set(cleaned).issubset(TIERS):
        raise ValueError("来源分层无效")
    return cleaned


def minimum_score(value):
    if type(value) is not int or not 0 <= value <= 10:
        raise ValueError("最低评分须为 0–10 的整数")
    return value


def parse_settings(cfg: dict) -> Settings:
    api_key = str(cfg.get("api_key") or os.getenv("AI_NEWS_API_KEY") or "").strip()
    base_url = str(cfg.get("base_url") or os.getenv("AI_NEWS_BASE_URL") or Settings.base_url).rstrip("/")
    model = str(cfg.get("model") or os.getenv("AI_NEWS_MODEL") or Settings.model).strip()
    raw_sources = _configured_sources(cfg)
    raw_pool = cfg.get("source_pool", {})
    sources = [item for item in raw_sources or [] if item["enabled"]]
    rss = cfg.get("rss_urls") or os.getenv("AI_NEWS_RSS_URLS", "")
    if isinstance(rss, str):
        rss_urls = tuple(x.strip() for x in rss.splitlines() if x.strip())
    else:
        rss_urls = tuple(str(x).strip() for x in rss if str(x).strip())
    selection = cfg.get("selection") if isinstance(cfg.get("selection"), dict) else {}
    mode = selection.get("mode", Settings.selection_mode)
    if mode not in ("channels", "curated"):
        raise ValueError("简报模式须为 channels 或 curated")
    selection_min_items = _bounded_int(selection.get("min_items", 1), 1, 1, 15)
    selection_max_items = _bounded_int(selection.get("max_items", 15), 15, 1, 15)
    selection_max_items = max(selection_min_items, selection_max_items)
    selection_target_items = _bounded_int(selection.get("target_items", 8), 8,
                                          selection_min_items, selection_max_items)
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
        source_pool_enabled=_as_bool(raw_pool.get("enabled", True), True),
        source_pool_max_candidates=_bounded_int(raw_pool.get("max_candidates", 80), 80, 1, 500),
        source_pool_default_max_items=_bounded_int(raw_pool.get("default_max_items", 12), 12, 1, 50),
        selection_min_items=selection_min_items,
        selection_mode=mode,
        selection_target_items=selection_target_items,
        selection_max_items=selection_max_items,
        selection_min_score=minimum_score(selection.get("min_score", Settings.selection_min_score)),
        selection_prefer_tiers=selection_list(selection.get("prefer_tiers", TIERS), "prefer_tiers"),
        selection_interests=selection_list(selection.get("interests", INTERESTS), "interests"),
        selection_avoid=selection_list(selection.get("avoid", AVOID), "avoid"),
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


def all_sources(cfg: dict) -> list[dict]:
    configured = _configured_sources(cfg)
    if configured is not None:
        return configured
    return [dict(s) for s in _fallback_sources(parse_settings(cfg).rss_urls)]


def source_configs(root: Path | None = None) -> list[dict]:
    return all_sources(read_config(root))


def source_options(item: dict, source: dict):
    for key, choices in (("kind", SOURCE_KINDS), ("tier", (*TIERS, "discovery"))):
        if key in source:
            value = source[key]
            if value in ("", None):
                item.pop(key, None)
            elif value not in choices:
                raise ValueError(f"未知的来源 {key}")
            else:
                item[key] = value
    if trending.is_board(item):
        spec = dict(item)
        for key in ("since", "language"):
            if key in source:
                spec[key] = source[key]
            else:
                spec.pop(key, None)
        item.update(trending.normalize(spec))
    else:
        item.pop("since", None)
        item.pop("language", None)
    for key, low, high in (("priority", 0, 100), ("max_items", 1, 50)):
        if key not in source:
            continue
        value = source[key]
        if value in ("", None):
            item.pop(key, None)
        elif type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} 须为 {low}–{high} 的整数")
        else:
            item[key] = value


def add_news_source(source: dict, root: Path | None = None) -> dict:
    import re
    root = root or ROOT
    item = {key: str(source.get(key) or "").strip() for key in ("id", "name", "url")}
    item["enabled"] = _as_bool(source.get("enabled"), True)
    if not re.fullmatch(r"[\w-][\w.-]{0,79}", item["id"]) or item["id"].endswith(".") or not item["name"]:
        raise ValueError("新闻源必须填写有效 id 和 name")
    parsed = urlsplit(item["url"])
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or any(c.isspace() or c == "\\" for c in item["url"]) or parsed.port == 0):
        raise ValueError("新闻源 URL 必须是 HTTP 或 HTTPS 地址")
    source_options(item, source)
    cfg = read_config(root)
    raw = all_sources(cfg)
    if any(old["id"].casefold() == item["id"].casefold() for old in raw):
        raise ValueError(f"新闻源 id 已存在: {item['id']}")
    cfg.setdefault("source_pool", {})["sources"] = [*raw, item]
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
