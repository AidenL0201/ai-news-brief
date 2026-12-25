"""Fetch a bounded set of RSS entries for the editorial model."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.error import URLError
from urllib.request import Request, urlopen
import re
import xml.etree.ElementTree as ET

from .editions import CN

DEFAULT_RSS_URLS = (
    "https://openai.com/news/rss.xml",
    "https://www.anthropic.com/news/rss.xml",
    "https://deepmind.google/discover/blog/rss.xml",
    "https://huggingface.co/blog/feed.xml",
    "https://www.technologyreview.com/feed/",
)


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            return None


def _text(node: ET.Element | None) -> str:
    if node is None:
        return ""
    return re.sub(r"\\s+", " ", unescape("".join(node.itertext()))).strip()


def fetch_entries(urls, since: datetime, until: datetime, limit: int = 80) -> list[dict]:
    rows = []
    for url in urls:
        try:
            req = Request(url, headers={"User-Agent": "ainews/1.0"})
            with urlopen(req, timeout=20) as response:
                root = ET.fromstring(response.read())
        except (OSError, ET.ParseError, URLError):
            continue
        for item in root.iter():
            if item.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
                continue
            title = _text(next((n for n in item if n.tag.rsplit("}", 1)[-1] == "title"), None))
            link_node = next((n for n in item if n.tag.rsplit("}", 1)[-1] == "link"), None)
            link = (link_node.attrib.get("href") if link_node is not None else None) or _text(link_node)
            published = next((n for n in item if n.tag.rsplit("}", 1)[-1] in ("published", "updated", "pubDate")), None)
            stamp = _date(_text(published))
            summary = _text(next((n for n in item if n.tag.rsplit("}", 1)[-1] in ("description", "summary", "content")), None))
            if title and link and stamp and since < stamp <= until:
                # The editorial window is expressed in Asia/Shanghai. Keeping the
                # candidate timestamp in that same zone prevents the model from
                # comparing a UTC clock value with a +08:00 window incorrectly.
                rows.append({"title": title, "url": link,
                             "published_at": stamp.astimezone(CN).isoformat(timespec="seconds"),
                             "summary": summary[:800], "feed": url})
    rows.sort(key=lambda x: x["published_at"], reverse=True)
    return rows[:limit]
