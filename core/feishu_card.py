"""Build unsigned Feishu cards from validated issues. No credentials or network."""
from __future__ import annotations

import json
import re
from urllib.parse import quote

from .editions import title
from . import notification_trending

TEMPLATES = ("focus", "headlines", "full")
MAX_BYTES = 20_000
# Leave space for the optional timestamp and signature, including JSON punctuation.
SIGNATURE_BYTES = 100


def encode(obj: dict) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def safe(text: str) -> str:
    # Treat article text as data, especially <at id=all> and Markdown links.
    return re.sub(r"[&<>*~\[\]()#:_|\\\x60!]", lambda m: f"&#{ord(m[0])};", text)


def link(label: str, url: str) -> str:
    # Validation has already restricted the scheme to http(s). Escape link delimiters.
    target = quote(url, safe=":/?#@!$&'+,;=%-._~")
    return f"[{safe(label)}]({target})"


def plain(text: str) -> dict:
    return {"tag": "plain_text", "content": text}


def md(text: str) -> dict:
    return {"tag": "markdown", "content": text}


def grey(text: str) -> str:
    return f"<font color='grey'>{safe(text)}</font>"


def highlight(elements: list[dict]) -> dict:
    return {"tag": "column_set", "flex_mode": "none", "columns": [
        {"tag": "column", "width": "weighted", "weight": 1, "padding": "12px",
         "background_style": "blue-50",
         "vertical_spacing": "8px", "elements": elements}]}


def headline(i: int, row: dict) -> str:
    return f"**{i:02}**  {link(row['title'], row['url'])}"


def context(row: dict) -> str:
    stamp = row["published_at"][5:16].replace("T", " ")
    source = link(row["source"], row["url"])
    if row.get("evidence"):
        source += " · " + link("补充依据", row["evidence"])
    return (f"**影响**  {safe(row['impact'])}\n"
            f"{grey(row['category'] + ' · ' + stamp)} · {source}")


def story(i: int, row: dict) -> dict:
    return md(f"**{i:02}  {safe(row['title'])}**\n{safe(row['summary'])}\n"
              f"{context(row)}")


def panel(label: str, elements: list[dict]) -> dict:
    return {"tag": "collapsible_panel", "expanded": False,
            "header": {"title": plain(label), "width": "fill",
                       "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined",
                                "size": "16px 16px"},
                       "icon_position": "right", "icon_expanded_angle": 180},
            "vertical_spacing": "8px", "elements": elements}


def featured_story(i: int, row: dict) -> dict:
    # Split the summary once so opening a story never repeats its visible text.
    lead, *rest = re.split(r"(?<=[。！？])", row["summary"], maxsplit=1)
    details = [md(safe(part)) for part in rest if part.strip()]
    details.append(md(context(row)))
    return highlight([
        {**md(headline(i, row)), "text_size": "heading-4"},
        md(safe(lead)),
        panel("影响与来源", details),
    ])


def build(issue: dict, template: str) -> dict:
    rows = issue["items"]
    count = len(rows)
    cutoff = issue["through"][11:16] if "through" in issue else "07:30"
    subtitle = f"{issue['date']}  ·  北京时间 {cutoff} 截稿"
    card = {
        "schema": "2.0",
        "config": {"update_multi": True,
                   "summary": {"content": f"{title(issue)} · {issue['date']} · {count} 条"}},
        "header": {"template": "blue",
                   "title": plain(title(issue)), "subtitle": plain(subtitle),
                   "text_tag_list": [{"tag": "text_tag", "text": plain(f"{count} 条"), "color": "blue"}]},
        "body": {"direction": "vertical", "padding": "12px", "vertical_spacing": "12px",
                 "elements": []}}
    blocks = card["body"]["elements"]
    if issue.get("note"):
        blocks.append(md(grey(issue["note"])))
    if rows and template == "focus":
        blocks.extend(featured_story(i, row) for i, row in enumerate(rows[:3], 1))
        remaining = [story(i, row) for i, row in enumerate(rows[3:], 4)]
        if remaining:
            more = panel(f"更多动态 · {len(remaining)} 条", remaining)
            more.update(border={"color": "grey-200", "corner_radius": "8px"},
                        padding="12px", vertical_spacing="12px")
            blocks.append(more)
    elif rows and template == "headlines":
        lines = [md(headline(i, row) + "  " + grey(row["category"]))
                 for i, row in enumerate(rows, 1)]
        blocks.append(highlight(lines[:3]))
        if len(lines) > 3:
            blocks.append(md("**更多动态**"))
            blocks.extend(lines[3:])
    elif rows and template == "full":
        blocks.extend(story(i, row) for i, row in enumerate(rows, 1))
    return {"msg_type": "interactive", "card": card}


def prepare(issue: dict, template: str, *, boards=(), require_trending=False) -> tuple[dict, str]:
    if template not in TEMPLATES:
        raise ValueError("template 须为 focus、headlines 或 full")
    if require_trending and not boards:
        raise ValueError("没有可用热榜快照，未发送测试消息")
    # Keep one notification per issue. Never cut a URL, a sentence or a JSON body.
    for variant in dict.fromkeys((template, "headlines")):
        payload = build(issue, variant)
        if len(encode(payload)) + SIGNATURE_BYTES <= MAX_BYTES:
            blocks = payload["card"]["body"]["elements"]
            for board in boards:
                heading = "GitHub 热榜 · " + notification_trending.label(board)
                metadata = grey(notification_trending.timestamp(board))
                rows = [md(f"{row['rank']}. {link(row['repo'], notification_trending.repo_url(row))}")
                        for row in board["items"]]
                blocks.append(panel(heading, [md(f"{metadata} · {link('查看榜单', board['url'])}"), *rows]))
                if len(encode(payload)) + SIGNATURE_BYTES > MAX_BYTES:
                    if require_trending:
                        raise ValueError("热榜无法完整放入测试卡片，未发送")
                    blocks.pop()
            return payload, variant
    raise ValueError("标题版仍超过飞书单条消息大小限制，未推送")
