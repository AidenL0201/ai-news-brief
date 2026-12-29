"""Local account provisioning and the editable subset of service configuration."""
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfoNotFoundError

from . import config, notify
from .editions import Schedule
from .feishu_card import DEFAULT_TEMPLATE, check_reader_url

ACCOUNT = "admin.secret"
TTL = 8 * 3600
_lock = threading.Lock()
_sessions = {}
_attempts = {}
_revision_key = secrets.token_bytes(32)


class Invalid(ValueError):
    """Validation message safe to display in the browser."""


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000).hex()


def set_account(root, user, password):
    if not 1 <= len(user.strip()) <= 80 or not 12 <= len(password.strip()) <= 256:
        raise Invalid("账号须为 1–80 个字符，密码须为 12–256 个字符")
    salt = secrets.token_hex(16)
    record = dict(user=user.strip(), salt=salt, digest=_hash(password, salt))
    config.atomic_write(root / ACCOUNT, json.dumps(record))


def login(root, address, user, password):
    now = time.monotonic()
    with _lock:
        for ip, (_, expiry) in list(_attempts.items()):
            if expiry <= now:
                del _attempts[ip]
        count, expiry = _attempts.get(address, (0, now + 300))
        if count >= 8:
            return None
        _attempts[address] = (count + 1, expiry)
    path = root / ACCOUNT
    if not path.exists():
        return False
    account = json.loads(path.read_text(encoding="utf-8"))
    digest = _hash(password, account["salt"])
    if not hmac.compare_digest(account["digest"], digest) or user != account["user"]:
        return False
    token = secrets.token_urlsafe(32)
    with _lock:
        _attempts.pop(address, None)
        for key, (end, _) in list(_sessions.items()):
            if end <= now:
                del _sessions[key]
        if len(_sessions) >= 64:
            del _sessions[next(iter(_sessions))]
        _sessions[token] = (now + TTL, digest)
    return token


def authenticated(root, token):
    with _lock:
        end, digest = _sessions.get(token, (0, None))
    path = root / ACCOUNT
    return (end > time.monotonic() and path.exists()
            and json.loads(path.read_text(encoding="utf-8"))["digest"] == digest)


def logout(token):
    with _lock:
        _sessions.pop(token, None)


def _revision(cfg):
    return hmac.digest(_revision_key, json.dumps(cfg, sort_keys=True).encode(), "sha256").hex()


def view(root):
    cfg = config.read_config(root)
    settings = config.parse_settings(cfg)
    sources = config.all_sources(cfg)
    channels = notify.parse_channels(cfg)
    return dict(
        revision=_revision(cfg),
        model=dict(model=settings.model, base_url=settings.base_url, timeout=settings.timeout,
                   has_key=bool(settings.api_key), env_key=bool(os.getenv("AI_NEWS_API_KEY"))),
        news_sources=[dict(id=s.get("id") or f"rss-{i}", name=s.get("name") or s["url"],
                           url=s["url"], enabled=config._as_bool(s.get("enabled"), True),
                           **{key: s[key] for key in ("kind", "tier", "priority", "max_items", "since", "language") if key in s})
                      for i, s in enumerate(sources, 1)],
        builtin_sources=config.DEFAULT_NEWS_SOURCES,
        source_pool=dict(enabled=settings.source_pool_enabled,
                         max_candidates=settings.source_pool_max_candidates,
                         default_max_items=settings.source_pool_default_max_items),
        selection=settings.selection(),
        legacy=channels is None and (root / "feishu.local.json").exists(),
        notifications=[dict(id=c["id"], type=c["type"], enabled=c.get("enabled", False),
                            include_trending=c.get("include_trending", False),
                            reader_url=c.get("reader_url", "") if c["type"] == "feishu" else "",
                            template=c.get("template", DEFAULT_TEMPLATE), has_secret=bool(c.get("secret")),
                            has_webhook=bool(c.get("webhook") or c.get("url"))) for c in channels or []],
        schedule=dict(enabled=settings.schedule_enabled, mode=settings.schedule_mode,
                      morning_time=settings.schedule_time, evening_time=settings.schedule_evening_time,
                      timezone=settings.schedule_timezone, publish=settings.schedule_publish))


def field(row, key, required=True):
    val = row.get(key, "")
    if not isinstance(val, str) or (required and not val.strip()) or any(ord(c) < 32 for c in val):
        raise Invalid(f"请检查 {key} 的值")
    return val.strip()


def check_url(url, https=False):
    parsed = urlsplit(url)
    if (parsed.scheme not in (("https",) if https else ("http", "https"))
            or not parsed.hostname or parsed.username is not None or parsed.port == 0
            or any(c.isspace() or c == "\\" for c in url)):
        raise Invalid("Webhook 须为 HTTPS 地址" if https else "请输入有效的 HTTP 或 HTTPS 地址")
    return parsed


def _replace(target, row, key):
    value = field(row, key, False)
    if row.get("clear_" + key) is True:
        target.pop(key, None)
    elif value:
        target[key] = value


def _rows(rows):
    if not isinstance(rows, list):
        raise Invalid("请提交列表")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get("enabled")) is not bool:
            raise Invalid("请检查启用状态")
        name = field(row, "id")
        if not re.fullmatch(r"[\w-][\w.-]{0,79}", name) or name.endswith(".") or name.casefold() in seen:
            raise Invalid("标识须唯一，限 80 字以内的文字、数字、下划线、点和短横线，首尾不能为点")
        seen.add(name.casefold())
        yield name, row


def _channels(cfg, rows):
    old = {c["id"]: c for c in notify.parse_channels(cfg) or []}
    result = []
    for name, row in _rows(rows):
        kind = field(row, "type")
        if kind not in {"feishu", "dingtalk", "wecom", "slack", "discord", "webhook"}:
            raise Invalid("不支持此通知类型")
        item = old.get(name, {})
        if item.get("type") != kind:
            item = {}
        item.update(id=name, type=kind, enabled=row["enabled"])
        if "include_trending" in row:
            item["include_trending"] = row["include_trending"]
        if "url" in item:
            item["webhook"] = item.get("webhook") or item["url"]
            del item["url"]
        _replace(item, row, "webhook")
        if kind in ("feishu", "dingtalk"):
            _replace(item, row, "secret")
        if kind == "feishu":
            item["template"] = row.get("template", DEFAULT_TEMPLATE)
            if "reader_url" in row:
                try:
                    item["reader_url"] = check_reader_url(field(row, "reader_url", False))
                except ValueError as exc:
                    raise Invalid(str(exc)) from None
        if item.get("webhook"):
            parsed = check_url(item["webhook"], True)
            if kind == "feishu" and (parsed.hostname != "open.feishu.cn" or
                                      not re.fullmatch("/open-apis/bot/v2/hook/[^/]+", parsed.path)):
                raise Invalid("飞书机器人地址格式不正确")
        elif item["enabled"]:
            raise Invalid("启用通知前请填写 Webhook")
        result.append(item)
    cfg.pop("channels", None)
    cfg["notifications"] = result
    notify.parse_channels(cfg)


def add_source(root, data):
    with _lock:
        try:
            return config.add_news_source(data, root)
        except ValueError as exc:
            raise Invalid(str(exc)) from None


def _save_sources(cfg, rows):
    previous = {s["id"]: s for s in config.all_sources(cfg)}
    sources = []
    for name, row in _rows(rows):
        url = field(row, "url")
        check_url(url)
        item = dict(previous.get(name, {}), id=name, name=field(row, "name"), url=url, enabled=row["enabled"])
        try:
            config.source_options(item, row)
        except ValueError as exc:
            raise Invalid(str(exc)) from None
        sources.append(item)
    cfg.setdefault("source_pool", {})["sources"] = sources


def _integer(row, key, upper):
    value = row.get(key)
    if type(value) is not int or not 1 <= value <= upper:
        raise Invalid(f"{key} 须为 1–{upper} 的整数")
    return value


def save(root, data):
    with _lock:
        cfg = config.read_config(root)
        if data.get("revision") != _revision(cfg):
            raise Invalid("配置已变化，请刷新页面后重试")
        section, row = data["section"], data["value"]
        current = config.parse_settings(cfg)
        if section == "model":
            url = field(row, "base_url").rstrip("/")
            parsed = check_url(url)
            if parsed.query or parsed.fragment:
                raise Invalid("模型地址不能包含查询参数或片段")
            if type(row["timeout"]) is not int or not 1 <= row["timeout"] <= 3600:
                raise Invalid("超时须为 1–3600 秒的整数")
            _replace(cfg, row, "api_key")
            if url != current.base_url and current.api_key and not field(row, "api_key", False):
                if cfg.get("api_key") or os.getenv("AI_NEWS_API_KEY"):
                    raise Invalid("更换模型地址时请重新输入 API Key，以免将原密钥发往新地址")
            cfg.update(model=field(row, "model"), base_url=url, timeout=row["timeout"])
        elif section == "news_sources":
            _save_sources(cfg, row)
        elif section == "source_pool":
            if type(row.get("enabled")) is not bool:
                raise Invalid("请检查新闻池开关")
            pool = cfg.setdefault("source_pool", {})
            pool.update(enabled=row["enabled"], max_candidates=_integer(row, "max_candidates", 500),
                        default_max_items=_integer(row, "default_max_items", 50))
            if "sources" in row:
                _save_sources(cfg, row["sources"])
        elif section == "selection":
            low, target, high = (_integer(row, "min_items", 15),
                                 _integer(row, "target_items", 15),
                                 _integer(row, "max_items", 15))
            if not low <= target <= high:
                raise Invalid("最低条数、目标条数和日报上限必须按顺序设置")
            selection = cfg.setdefault("selection", {})
            if "mode" in row:
                if row["mode"] not in ("channels", "curated"):
                    raise Invalid("请选择有效的简报模式")
                selection["mode"] = row["mode"]
            selection.update(min_items=low, target_items=target, max_items=high)
            if "min_score" in row:
                try:
                    selection["min_score"] = config.minimum_score(row["min_score"])
                except ValueError as exc:
                    raise Invalid(str(exc)) from None
            for key in ("prefer_tiers", "interests", "avoid"):
                if key in row:
                    try:
                        selection[key] = config.selection_list(row[key], key)
                    except ValueError as exc:
                        raise Invalid(str(exc)) from None
        elif section == "notifications":
            _channels(cfg, row)
        elif section == "schedule":
            schedule = cfg.setdefault("schedule", {})
            for key in ("enabled", "publish"):
                if type(row[key]) is not bool:
                    raise Invalid("请检查调度开关")
                schedule[key] = row[key]
            for key in ("mode", "morning_time", "evening_time", "timezone"):
                schedule[key] = field(row, key)
            if current.legacy_schedule and row["mode"] == "morning":
                schedule["time"] = schedule.pop("morning_time")
            try:
                Schedule(config.parse_settings(cfg))
            except ZoneInfoNotFoundError:
                raise Invalid("无法识别该时区") from None
            except ValueError as exc:
                raise Invalid(str(exc)) from None
        else:
            raise Invalid("未知配置项")
        config.write_config(root, cfg)
        return view(root)


if __name__ == "__main__":
    username = input("管理员账号 > ").strip()
    password = getpass.getpass("密码（至少 12 位）> ")
    if password != getpass.getpass("再次输入密码 > "):
        raise SystemExit("两次输入不一致，未修改账号")
    try:
        set_account(config.ROOT, username, password)
    except Invalid as error:
        raise SystemExit(str(error))
    print("管理员已设置，原登录会话已失效。")
