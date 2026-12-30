"""Opt-in delivery to one Feishu group webhook. Never log credentials or HTTP bodies."""
from __future__ import annotations

import base64
import hmac
from http.client import HTTPSConnection, HTTPException
import json
from pathlib import Path
import re
import time

from .editions import delivery_key
from .config import read_config
from .feishu_card import DEFAULT_TEMPLATE, check_reader_url, encode, MAX_BYTES, prepare_pages, TEMPLATES
from . import editorial, notification_trending

CONFIG = "feishu.local.json"
HOST = "open.feishu.cn"
ERRORS = {
    11246: "检查飞书卡片的组件和字段",
    19021: "检查签名密钥和电脑时间",
    19022: "检查机器人 IP 白名单",
    19024: "检查机器人关键词",
    11232: "触发限流，请稍后手动补发",
    9499: "检查卡片格式",
}


def settings(root: Path) -> dict:
    try:
        data = json.loads((root / CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"enabled": False}
    except (ValueError, RecursionError):
        raise ValueError(f"{CONFIG} 须为 UTF-8 JSON 文件") from None
    if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
        raise ValueError(f"{CONFIG} 的 enabled 须为 true 或 false")
    if type(data.get("include_trending", False)) is not bool:
        raise ValueError("include_trending 须为 true 或 false")
    if "reader_url" in data:
        data["reader_url"] = check_reader_url(data["reader_url"])
    if data["enabled"]:
        url = data.get("webhook")
        if not isinstance(url, str) or not re.fullmatch(
                r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[a-zA-Z0-9_-]+", url):
            raise ValueError("请填写飞书自定义机器人的完整 HTTPS Webhook")
        secret = data.get("secret", "")
        if not isinstance(secret, str) or secret.strip() != secret or not secret.isprintable():
            raise ValueError("secret 须为签名密钥字符串，未开启签名时填空字符串")
        if data.get("template", DEFAULT_TEMPLATE) not in TEMPLATES:
            raise ValueError("template 须为 focus、headlines 或 full")
    return data


def request_body(payload: dict, secret: str) -> bytes:
    if secret:
        stamp = str(int(time.time()))
        key = f"{stamp}\n{secret}".encode("utf-8")
        signature = base64.b64encode(hmac.digest(key, b"", "sha256")).decode("ascii")
        payload = dict(payload, timestamp=stamp, sign=signature)
    body = encode(payload)
    if len(body) > MAX_BYTES:
        raise ValueError("消息超过飞书单条消息大小限制")
    return body


def post(webhook: str, body: bytes) -> tuple[int, str]:
    # Fixed HTTPS host and no redirects. A timeout does not imply non-delivery.
    conn = HTTPSConnection(HOST, timeout=10)
    try:
        conn.request("POST", webhook.removeprefix(f"https://{HOST}"), body,
                     {"Content-Type": "application/json; charset=utf-8"})
        response = conn.getresponse()
        if response.status != 200:
            raise HTTPException(f"HTTP {response.status}")
        result = json.loads(response.read(65536))
        if not isinstance(result, dict):
            raise ValueError("响应格式错误")
        code = result.get("code", result.get("StatusCode"))
        if type(code) is not int:
            raise ValueError("缺少飞书响应码")
        hint = ERRORS.get(code, "飞书拒绝请求，请核对机器人设置")
        if code == 11246:
            # Only surface recognized field names and numeric subcodes, never raw replies.
            msg = str(result.get("msg", ""))
            subcode = re.search(r"ErrCode:\s*(\d{3,8})\b", msg)
            if subcode:
                hint += "，子错误码 " + subcode[1]
            fields = re.findall(r"\b(?:width_mode|column_set|column|corner_radius|header|icon|token|"
                                r"border|color|summary|text_tag_list|collapsible_panel|markdown|"
                                r"background_style|padding|vertical_spacing|content|url|schema)\b", msg)
            if fields:
                hint += "，涉及 " + "、".join(dict.fromkeys(fields))
        return code, hint
    finally:
        conn.close()


def dispatch(webhook, bodies):
    """Keep the per-issue claim if any card was accepted or its outcome is uncertain."""
    for i, body in enumerate(bodies):
        try:
            if i:
                time.sleep(0.35)
            code, hint = post(webhook, body)
        except (OSError, HTTPException, ValueError, RecursionError):
            return {"status": "unknown", "parts": len(bodies), "confirmed": i,
                    "message": f"第 {i+1} 张卡片结果未知，请核对群消息，未自动补发"}
        if code:
            return {"status": "partial" if i else "failed", "code": code, "message": hint,
                    "parts": len(bodies), "confirmed": i}
    return {"status": "sent", "parts": len(bodies), "bytes": sum(map(len, bodies))}


def deliver(root: Path, issue: dict, *, test_mode: bool = False, include_trending=False) -> dict:
    issue = editorial.for_delivery(issue)
    if not issue["items"]:
        return {"status": "empty"}
    try:
        # A retired legacy robot must not bypass the active channel list via the old CLI.
        current = read_config(root)
        if current.get("notifications", current.get("channels")) is not None:
            return {"status": "disabled", "message": "已使用多渠道配置，旧版飞书入口已停用"}
        config = settings(root)
        if not config["enabled"]:
            return {"status": "disabled"}
        if test_mode:
            issue = dict(issue, _test_mode=True)
        attach = config.get("include_trending") or (test_mode and include_trending)
        boards = notification_trending.load_boards(root) if attach else ()
        pages, template = prepare_pages(issue, config.get("template", DEFAULT_TEMPLATE), boards=boards,
                                        require_trending=test_mode and include_trending,
                                        reader_url=config.get("reader_url", ""))
        bodies = [request_body(page, config.get("secret", "")) for page in pages]
        marker = None
        if not test_mode:
            folder = root / ".feishu"
            marker = folder / f"{delivery_key(issue, folder)}.state"
            marker.parent.mkdir(exist_ok=True)
            try:
                # One exclusive claim across processes, retained if the outcome is uncertain.
                with marker.open("x", encoding="ascii") as handle:
                    handle.write("pending")
            except FileExistsError:
                if marker.read_bytes() == b"sent":
                    return {"status": "already_sent"}
                return {"status": "unknown", "message": "该期正在发送或结果待核对，请先查看群消息"}
    except UnicodeError:
        return {"status": "failed", "message": "请检查配置和稿件的字符编码"}
    except ValueError as exc:
        return {"status": "failed", "message": str(exc)}
    except OSError:
        return {"status": "failed", "message": "无法读写飞书配置或状态文件，未发送"}

    try:
        result = dispatch(config["webhook"], bodies)
        if result["status"] != "sent":
            if marker and result["status"] == "failed":
                marker.unlink()
            return result
        if marker:
            marker.write_bytes(b"sent")
    except (OSError, HTTPException, ValueError, RecursionError):
        return {"status": "unknown", "message": "未能确认推送结果，请核对群消息后再决定是否补发"}
    return {**result, "test_mode": test_mode, "template": template,
            "fallback": template != config.get("template", DEFAULT_TEMPLATE)}
