"""Configurable notification channels for published AI briefs.

Supported channel types are feishu, dingtalk, wecom, slack, discord and webhook.
The legacy feishu.local.json remains supported when config.json has no channels.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .editions import delivery_key, title
from . import editorial, feishu, notification_trending
from .config import read_config
from .feishu_card import DEFAULT_TEMPLATE, check_reader_url, prepare_pages, TEMPLATES

CONFIG = "config.json"


def channels(root: Path) -> list[dict] | None:
    return parse_channels(read_config(root))


def parse_channels(cfg: dict) -> list[dict] | None:
    raw = cfg.get("notifications", cfg.get("channels"))
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("notifications 须为数组")
    result = []
    for i, channel in enumerate(raw, 1):
        if not isinstance(channel, dict):
            raise ValueError(f"notifications 第 {i} 项须为对象")
        item = dict(channel)
        item["id"] = str(item.get("id") or f"channel-{i}").strip()
        item["type"] = str(item.get("type") or "webhook").strip().lower()
        if item["type"] == "feishu" and "reader_url" in item:
            item["reader_url"] = check_reader_url(item["reader_url"])
        if type(item.get("enabled", False)) is not bool:
            raise ValueError(f"notifications 第 {i} 项 enabled 须为 true 或 false")
        if type(item.get("include_trending", False)) is not bool:
            raise ValueError(f"notifications 第 {i} 项 include_trending 须为 true 或 false")
        if item["enabled"] and item["type"] not in {"feishu", "dingtalk", "wecom", "slack", "discord", "webhook"}:
            raise ValueError(f"不支持通知类型 {item['type']}")
        if any(existing["id"] == item["id"] for existing in result):
            raise ValueError(f"通知渠道 id 重复: {item['id']}")
        if item["enabled"]:
            webhook = item.get("webhook") or item.get("url")
            if not isinstance(webhook, str) or not webhook.startswith("https://"):
                raise ValueError(f"通知渠道 {item['id']} 的 Webhook 必须是 HTTPS")
            if item["type"] == "feishu" and "open.feishu.cn/open-apis/bot/v2/hook/" not in webhook:
                raise ValueError("飞书 Webhook 地址格式不正确")
            if item["type"] == "feishu" and item.get("template", DEFAULT_TEMPLATE) not in TEMPLATES:
                raise ValueError("飞书 template 须为 focus、headlines 或 full")
        result.append(item)
    return result


def _text(issue: dict, kind: str, boards) -> str:
    lines = [f"{title(issue)} · {issue['date']}", ""]
    if issue.get("note"):
        lines += [issue["note"], ""]
    channel = None
    for i, row in enumerate(issue["items"], issue.get("_offset", 0) + 1):
        if row.get("channel") and row["channel"] != channel:
            channel = row["channel"]
            lines += [f"【{channel}】", ""]
        lines += [f"{i}. {row['title']}", row["summary"]]
        if row.get("original") and row["original"] != row["summary"]:
            lines.append(row["original"])
        if row.get("impact"):
            lines.append(f"影响：{row['impact']}")
        if row.get("label"):
            lines.append(row["label"] + " · " + row["published_at"][5:16].replace("T", " "))
        lines += [f"来源：{row['source']} {row['url']}", ""]
    text = "\n".join(lines).strip()
    for board in boards:
        heading = f"GitHub 热榜 · {notification_trending.label(board)}"
        section = [heading, notification_trending.timestamp(board)]
        for row in board["items"]:
            url = notification_trending.repo_url(row)
            repo = f"[{row['repo']}]({url})" if kind in ("dingtalk", "wecom") else url
            section.append(f"{row['rank']}. {repo}")
        combined = text + "\n\n" + "\n".join(section)
        # Bound the optional appendices without changing how the digest itself is rendered.
        fits = (len(combined.encode("utf-16-le")) <= 3800 if kind == "discord"
                else len(combined.encode("utf-8")) <= 4000)
        if fits:
            text = combined
    return text


def _marker(root: Path, channel_id: str, day: str) -> Path:
    return root / ".notify" / channel_id / f"{day}.state"


def _claim(root: Path, channel_id: str, day: str) -> tuple[Path, dict | None]:
    marker = _marker(root, channel_id, day)
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        with marker.open("x", encoding="ascii") as handle:
            handle.write("pending")
        return marker, None
    except FileExistsError:
        try:
            state = marker.read_text(encoding="ascii")
        except OSError:
            state = "pending"
        return marker, {"status": "already_sent" if state == "sent" else "unknown", "message": "该期已发送或结果待核对"}


def _post(url: str, payload: dict, timeout: int = 10) -> tuple[int, str]:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("通知 Webhook 必须使用 HTTPS")
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(url, data=body, method="POST", headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "ainews/1.0"})
    with urlopen(request, timeout=timeout) as response:
        response.read(65536)
        return response.status, ""


def _payload(channel: dict, issue: dict, boards=()) -> tuple[str, dict]:
    kind = channel["type"]
    if kind == "webhook":
        payload = {"title": title(issue), "edition": issue.get("edition", "morning"),
                   "date": issue["date"], "items": issue["items"]}
        if issue.get("layout"):
            payload["layout"] = issue["layout"]
        if issue.get("note"):
            payload["note"] = issue["note"]
        if boards:
            payload["trending"] = boards
        return channel["webhook"], payload
    text = _text(issue, kind, boards)
    if kind == "dingtalk":
        secret = str(channel.get("secret", ""))
        url = channel["webhook"]
        if secret:
            timestamp = str(int(time.time() * 1000))
            raw = f"{timestamp}\n{secret}".encode("utf-8")
            sign = base64.b64encode(hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()).decode("ascii")
            url += ("&" if "?" in url else "?") + urlencode({"timestamp": timestamp, "sign": sign})
        return url, {"msgtype": "markdown", "markdown": {"title": f"{title(issue)} · {issue['date']}", "text": text}}
    if kind == "wecom":
        return channel["webhook"], {"msgtype": "markdown", "markdown": {"content": text}}
    if kind == "slack":
        return channel["webhook"], {"text": text}
    return channel["webhook"], {"content": text if issue.get("layout") == "channels" else text[:1900]}


def _text_pages(issue, kind):
    if kind == "webhook" or issue.get("layout") != "channels":
        return [issue]
    pages = []
    current = dict(issue, items=[])
    for pos, row in enumerate(issue["items"]):
        trial = dict(current, items=current["items"] + [row])
        text = _text(trial, kind, ())
        fits = (len(text.encode("utf-16-le")) <= 3800 if kind == "discord"
                else len(text.encode("utf-8")) <= 4000)
        if not fits and current["items"]:
            pages.append(current)
            current = dict(issue, items=[row], _offset=pos, note=None)
        else:
            current = trial
    pages.append(current)
    return pages


def _deliver_one(root: Path, issue: dict, channel: dict, boards, *, test_mode=False, require_trending=False) -> dict:
    channel_id = channel["id"]
    if not channel.get("enabled", False):
        return {"id": channel_id, "type": channel["type"], "status": "disabled"}
    if not issue["items"]:
        return {"id": channel_id, "type": channel["type"], "status": "empty"}
    webhook = channel.get("webhook") or channel.get("url")
    if not isinstance(webhook, str) or not webhook.strip():
        return {"id": channel_id, "type": channel["type"], "status": "failed", "message": "未配置 Webhook"}
    marker = None
    if not test_mode:
        key = delivery_key(issue, root / ".notify" / channel_id)
        marker, existing = _claim(root, channel_id, key)
        if existing:
            return {"id": channel_id, "type": channel["type"], **existing}
    dispatched = False
    try:
        details = {}
        if channel["type"] == "feishu":
            requested = channel.get("template", DEFAULT_TEMPLATE)
            pages, actual = prepare_pages(issue, requested, boards=boards, require_trending=require_trending,
                                          reader_url=channel.get("reader_url", ""))
            bodies = [feishu.request_body(page, str(channel.get("secret", ""))) for page in pages]
            dispatched = True
            result = feishu.dispatch(webhook, bodies)
            if result["status"] != "sent":
                if marker and result["status"] == "failed":
                    marker.unlink(missing_ok=True)
                return {"id": channel_id, "type": channel["type"], **result}
            details = {"template": actual, "fallback": actual != requested, **result}
        else:
            pages = _text_pages(issue, channel["type"])
            for idx, page in enumerate(pages):
                url, payload = _payload(dict(channel, webhook=webhook), page, boards if idx == len(pages)-1 else ())
                dispatched = True
                status, _ = _post(url, payload)
                if status < 200 or status >= 300:
                    if marker and idx == 0:
                        marker.unlink(missing_ok=True)
                    return {"id": channel_id, "type": channel["type"], "status": "partial" if idx else "failed",
                            "confirmed": idx, "parts": len(pages), "message": f"远端返回 HTTP {status}"}
            details["parts"] = len(pages)
        if marker:
            marker.write_text("sent", encoding="ascii")
        return {"id": channel_id, "type": channel["type"], "status": "sent", "test_mode": test_mode, **details}
    except Exception:
        # Do not expose webhook URLs, secrets or raw remote response bodies.
        if not dispatched:
            if marker:
                marker.unlink(missing_ok=True)
            return {"id": channel_id, "type": channel["type"], "status": "failed", "message": "通知构建失败，未发送"}
        return {"id": channel_id, "type": channel["type"], "status": "unknown", "message": "未能确认推送结果，请核对目标群后再决定是否补发"}


def deliver(root: Path, issue: dict, *, test_mode: bool = False, channel_id=None, include_trending=False) -> dict:
    if not test_mode and (channel_id is not None or include_trending):
        raise ValueError("指定单个渠道或临时附带热榜仅支持 --test")
    configured = channels(root)
    if configured is None:
        if channel_id not in (None, "feishu"):
            raise ValueError("找不到指定的测试渠道")
        return feishu.deliver(root, issue, test_mode=test_mode, include_trending=include_trending)
    issue = editorial.for_delivery(issue)
    if test_mode:
        configured = [channel for channel in configured if channel.get("enabled")
                      and (channel_id is None or channel["id"] == channel_id)]
        if len(configured) != 1:
            raise ValueError("测试发送须使用 --channel 指定一个已启用的渠道")
        if include_trending:
            configured = [dict(configured[0], include_trending=True)]
        issue = dict(issue, _test_mode=True)
    boards = notification_trending.load_boards(root) if issue["items"] and any(
        channel.get("enabled") and channel.get("include_trending") for channel in configured) else ()
    results = [_deliver_one(root, issue, channel, boards if channel.get("include_trending") else (),
                            test_mode=test_mode, require_trending=include_trending)
               for channel in configured]
    active = [x for x in results if x["status"] not in ("disabled", "empty")]
    if not active:
        status = "empty" if not issue["items"] else "disabled"
    elif all(x["status"] == "already_sent" for x in active):
        status = "already_sent"
    elif all(x["status"] in ("sent", "already_sent") for x in active):
        status = "sent"
    elif any(x["status"] in ("sent", "already_sent", "partial") for x in active):
        status = "partial"
    else:
        status = active[0]["status"]
    return {"status": status, "channels": results}


def check(root: Path) -> dict:
    configured = channels(root)
    if configured is None:
        info = feishu.settings(root)
        return {"mode": "legacy-feishu", "enabled": info.get("enabled", False), "channels": [{"id": "feishu", "type": "feishu", "enabled": info.get("enabled", False)}]}
    return {"mode": "notifications", "enabled": any(x.get("enabled") for x in configured),
            "channels": [{"id": x["id"], "type": x["type"], "enabled": x.get("enabled", False)} for x in configured]}
