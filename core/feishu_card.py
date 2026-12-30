"""Build unsigned Feishu cards from validated issues. No credentials or network."""
from __future__ import annotations

import json
import re
from itertools import groupby, islice
from urllib.parse import quote, urlsplit

from .editions import issue_key, title
from . import notification_trending

DEFAULT_TEMPLATE = "headlines"
TEMPLATES = (DEFAULT_TEMPLATE, "focus", "full")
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


def check_reader_url(value):
    """Only a public reading endpoint, never a webhook or a signed URL."""
    if value == "":
        return value
    try:
        if isinstance(value, str) and not re.search(r'[\s\\?#<>"]', value):
            parts = urlsplit(value)
            if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                    and parts.port != 0 and parts.path.rstrip("/").endswith("/reader")):
                return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("请填写以 /reader 结尾的公开 HTTP 或 HTTPS 阅读页地址，不含账号、参数或锚点")


def _navigation(issue, reader_url, boards):
    if not reader_url:
        return ""
    url = check_reader_url(reader_url) + "?issue=" + issue_key(issue)
    links = [link("阅读本期网页版 ↗", url)]
    if boards:
        label = "GitHub 日榜" if len(boards) == 1 and boards[0]["since"] == "daily" else "GitHub 热榜"
        links.append(link(label + " ↗", url + "#trending"))
    return "　·　".join(links)


def _board_panel(board):
    heading = f"GitHub {notification_trending.label(board)} · 共 {len(board['items'])} 个项目"
    info = grey(notification_trending.timestamp(board)) + " · " + link("查看原榜", board["url"])
    rows = [md(f"{row['rank']}. {link(row['repo'], notification_trending.repo_url(row))}")
            for row in board["items"]]
    return panel(heading, [md(info), *rows])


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


def _first_channels(rows):
    return tuple(islice((name for name, _ in groupby(rows, key=lambda row: row["channel"])), 3))


def _channel_blocks(rows, template, offset, expanded, *, compact=False):
    for channel, group in groupby(rows, key=lambda row: row["channel"]):
        group = list(group)
        common = group[0]["label"] if compact and all(r["label"] == group[0]["label"] for r in group) else ""
        stories = []
        for row in group:
            offset += 1
            stamp = row["published_at"][5:16].replace("T", " ")
            label = stamp if common else row["label"] + " · " + stamp
            if row["source"] != channel:
                label += " · " + row["source"]
            lines = [headline(offset, row)]
            if template != "headlines":
                if row["summary"] != row["title"]:
                    lines.append(safe(row["summary"]))
                if row.get("original") and row["original"] != row["summary"]:
                    lines.append(grey(row["original"]))
            if row.get("also"):
                label += " · 同见 " + row["also"]
            lines.append(grey(label))
            stories.append(md("\n".join(lines)))
        heading = f"{channel} · {len(stories)} 条"
        if compact:
            if common:
                heading += " · " + common
            stories = [md("\n\n".join(s["content"] for s in stories[i:i+6]))
                       for i in range(0, len(stories), 6)]
        block = panel(heading, stories)
        if template == "headlines":
            block["expanded"] = channel in expanded
        else:
            block["expanded"] = template == "full" or channel in ("Tibo · @thsottiaux", "今日必读") or len(stories) <= 2
        yield block


def build(issue: dict, template: str, *, expanded=None, navigation="", compact=False) -> dict:
    rows = issue["items"]
    count = len(rows)
    card = {
        "schema": "2.0",
        "config": {"update_multi": True,
                   "summary": {"content": f"{title(issue)} · {issue['date']} · {count} 条"}},
        "header": {"template": "blue",
                   "title": plain(title(issue)), "subtitle": plain(issue["date"]),
                   "text_tag_list": [{"tag": "text_tag", "text": plain(f"{count} 条"), "color": "blue"}]},
        "body": {"direction": "vertical", "padding": "12px", "vertical_spacing": "12px",
                 "elements": []}}
    blocks = card["body"]["elements"]
    if issue.get("note"):
        blocks.append(md("**本期导读**  " + safe(issue["note"])) if issue.get("layout") == "channels" and rows
                      else md(grey(issue["note"])))
    if navigation:
        blocks.append(md(navigation))
    if issue.get("layout") == "channels":
        if expanded is None:
            expanded = _first_channels(rows)
        blocks.extend(_channel_blocks(rows, template, issue.get("_offset", 0), expanded, compact=compact))
    elif rows and template == "focus":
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


def prepare(issue: dict, template: str, *, boards=(), require_trending=False, reader_url="") -> tuple[dict, str]:
    if template not in TEMPLATES:
        raise ValueError("template 须为 focus、headlines 或 full")
    if require_trending and not boards:
        raise ValueError("没有可用热榜快照，未发送测试消息")
    # Keep one notification per issue. Never cut a URL, a sentence or a JSON body.
    for variant in dict.fromkeys((template, "headlines")):
        payload = build(issue, variant, navigation=_navigation(issue, reader_url, boards))
        if len(encode(payload)) + SIGNATURE_BYTES <= MAX_BYTES:
            blocks = payload["card"]["body"]["elements"]
            for board in boards:
                blocks.append(_board_panel(board))
                if len(encode(payload)) + SIGNATURE_BYTES > MAX_BYTES:
                    if require_trending:
                        raise ValueError("热榜无法完整放入测试卡片，未发送")
                    blocks.pop()
            return payload, variant
    raise ValueError("标题版仍超过飞书单条消息大小限制，未推送")


def prepare_pages(issue, template, *, boards=(), require_trending=False, reader_url=""):
    """Preflight every part before sending. Keep channels together whenever possible."""
    if issue.get("layout") != "channels":
        payload, actual = prepare(issue, template, boards=boards, require_trending=require_trending,
                                  reader_url=reader_url)
        return [payload], actual
    if template not in TEMPLATES or (require_trending and not boards):
        raise ValueError("请检查模板或热榜快照")
    pages = []
    rows = issue["items"]
    # Compute once for the whole edition, including sections split across cards.
    expanded = _first_channels(rows)
    navigation = _navigation(issue, reader_url, boards)
    start = 0

    def page(chunk):
        return build(dict(issue, items=chunk, _offset=start, note=None if start else issue.get("note")),
                     template, expanded=expanded, navigation="" if start else navigation)

    def fits(payload):
        return len(encode(payload)) + SIGNATURE_BYTES + 100 <= MAX_BYTES

    # Try a shared section label and grouped Markdown before splitting a
    # headline edition. Keep every link, timestamp, byline and ranking.
    if template == "headlines":
        for compact in (False, True):
            candidate = build(issue, template, expanded=expanded, navigation=navigation, compact=compact)
            candidate["card"]["body"]["elements"].extend(_board_panel(b) for b in boards)
            if len(encode(candidate)) + SIGNATURE_BYTES <= MAX_BYTES:
                return [candidate], template

    current = []
    for _, group in groupby(rows, key=lambda row: row["channel"]):
        section = list(group)
        if current and not fits(page(current + section)):
            pages.append(page(current))
            start += len(current)
            current = []
        for row in section:
            if current and not fits(page(current + [row])):
                pages.append(page(current))
                start += len(current)
                current = []
            current.append(row)
    pages.append(page(current))
    for board in boards:
        block = _board_panel(board)
        blocks = pages[-1]["card"]["body"]["elements"]
        blocks.append(block)
        if fits(pages[-1]):
            continue
        # Move the whole ranking to the next card before splitting a large board.
        blocks.pop()
        empty = dict(issue, items=[], note=None)
        pages.append(build(empty, template))
        pages[-1]["card"]["body"]["elements"].append(block)
        if fits(pages[-1]):
            continue
        heading = block["header"]["title"]["content"]
        info, *stories = block["elements"]
        block["elements"] = [info]
        for story in stories:
            block["elements"].append(story)
            if not fits(pages[-1]):
                block["elements"].pop()
                if len(block["elements"]) == 1:
                    raise ValueError("单条热榜内容超过飞书限制，未推送")
                pages.append(build(empty, template))
                block = panel(heading, [info, story])
                pages[-1]["card"]["body"]["elements"].append(block)
    for index, payload in enumerate(pages, 1):
        card = payload["card"]
        if len(pages) > 1:
            part = f" · {index}/{len(pages)}"
            card["header"]["title"]["content"] += part
            card["config"]["summary"]["content"] = f"{title(issue)}{part} · {issue['date']} · 共 {len(rows)} 条"
            card["header"]["text_tag_list"][0]["text"] = plain(f"共 {len(rows)} 条")
        if len(encode(payload)) + SIGNATURE_BYTES > MAX_BYTES:
            raise ValueError("单条内容超过飞书限制，未推送")
    return pages, template
