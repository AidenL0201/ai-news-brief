"""Fetch bounded, tiered RSS, Atom, JSON and public X entries."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from time import sleep
from urllib.parse import quote, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import re
import xml.etree.ElementTree as ET

from . import trending
from .editions import CN
from .config import DEFAULT_NEWS_SOURCES
from .digest import title_key, url_key

FOLLOW_BUILDERS_X_FEED = next(s["url"] for s in DEFAULT_NEWS_SOURCES if s["id"] == "follow-builders-x")
TIBO_ARCHIVE = "https://codex-reset.com/tibo/x/"
DEFAULT_RSS_URLS = tuple(source["url"] for source in DEFAULT_NEWS_SOURCES)
_X_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}
_NEXT_DATA_RE = re.compile(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', re.S)

class FeedError(ValueError):
    """Fixed diagnostic codes safe to show in the dashboard."""


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _text(node: ET.Element | None) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", unescape("".join(node.itertext()))).strip()


class _VisibleText(HTMLParser):
    """Keep the text budget for the article, not image URLs and markup."""
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _summary(text):
    if "<" not in text:
        return text[:800]
    parser = _VisibleText()
    try:
        parser.feed(text)
        parser.close()
    except AssertionError:
        # HTMLParser rejects some malformed declarations in otherwise valid XML.
        return ""
    return " ".join(" ".join(parser.parts).split())[:800]


def discovery_only(row):
    # Older saved HN entries used the submission time with the linked article URL.
    if (row.get("discovery_only") is True or row.get("source_tier") == "discovery"
            or row.get("source_id") == "hacker-news-ai"):
        return True
    body = row.get("summary")
    if not isinstance(body, str) or not body.strip():
        return "source_kind" in row or "summary" in row
    kind = row.get("source_kind")
    if kind not in {"github", "release"}:
        # A short X post uses its first line as the synthetic title.
        return kind in {"rss", "json"} and title_key(body) == title_key(row["title"])
    # Saved GitHub Atom entries from older versions lack verified release metadata.
    if kind == "release" and "prerelease" not in row and urlsplit(row["url"]).hostname == "github.com":
        return True
    if re.search(r"\bnightly\b", row["title"], re.IGNORECASE):
        return True
    title = title_key(row["title"])
    return title_key(body) in {"", title, "release" + title}


def _source_spec(source) -> dict:
    if isinstance(source, dict):
        spec = dict(source)
    else:
        spec = {"url": str(source)}
    spec["url"] = str(spec.get("url") or "").strip()
    spec["id"] = str(spec.get("id") or urlsplit(spec["url"]).hostname or "rss")
    spec["name"] = str(spec.get("name") or spec["id"])
    spec["kind"] = str(spec.get("kind") or "").strip().lower()
    spec["tier"] = str(spec.get("tier") or "custom").strip()
    if urlsplit(spec["url"]).hostname in {"hnrss.org", "www.hnrss.org"}:
        spec["tier"] = "discovery"
    try:
        spec["priority"] = int(spec.get("priority", 50))
    except (TypeError, ValueError):
        spec["priority"] = 50
    try:
        spec["max_items"] = max(1, int(spec.get("max_items", 12)))
    except (TypeError, ValueError):
        spec["max_items"] = 12
    return spec


def _is_x_profile(url: str) -> bool:
    parsed = urlsplit(url)
    return parsed.scheme in {"http", "https"} and parsed.hostname in _X_HOSTS and bool(parsed.path.strip("/"))


def _kind(spec: dict) -> str:
    if trending.is_board(spec):
        return trending.KIND
    kind = spec.get("kind") or ""
    if kind:
        return kind
    url = spec["url"]
    if _is_x_profile(url):
        return "x"
    if url == FOLLOW_BUILDERS_X_FEED or url.endswith("feed-x.json"):
        return "json_x"
    if url.startswith("https://api.github.com/repos/") and url.endswith("/releases"):
        return "github"
    if url.endswith((".json", "/json")):
        return "json"
    if "/releases.atom" in url or url.endswith(".atom"):
        return "release"
    return "rss"


def _request_bytes(url: str, *, attempts: int = 1) -> bytes:
    req = Request(url, headers={"User-Agent": "ainews/1.1", "Accept": "application/json, application/xml, text/xml, */*"})
    last_error = None
    for attempt in range(attempts):
        try:
            with urlopen(req, timeout=20) as response:
                body = response.read()
                if body[:2] == b"\x1f\x8b":
                    body = gzip.decompress(body)
                return body
        except HTTPError as exc:
            last_error = exc
            if exc.code not in {429, 500, 502, 503, 504} or attempt >= attempts - 1:
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            try:
                delay = min(4, max(1, int(retry_after)))
            except (TypeError, ValueError):
                delay = min(4, 2 ** attempt)
            sleep(delay)
        except (URLError, OSError) as exc:
            last_error = exc
            if attempt >= attempts - 1:
                raise
            sleep(min(4, 2 ** attempt))
    if last_error:
        raise last_error
    return b""


def _fetch_xml_entries(url: str, since: datetime, until: datetime, *, use_updated: bool = False) -> tuple[list[dict], dict]:
    root = ET.fromstring(_request_bytes(url))
    if root.tag.rsplit("}", 1)[-1].lower() not in ("rss", "feed", "rdf"):
        raise FeedError("invalid_xml")
    rows = []
    latest = None
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        title = _text(next((n for n in item if n.tag.rsplit("}", 1)[-1] == "title"), None))
        link_node = next((n for n in item if n.tag.rsplit("}", 1)[-1] == "link" and (not n.get("rel") or n.get("rel") == "alternate")), None)
        link = (link_node.attrib.get("href") if link_node is not None else None) or _text(link_node)
        fields = {n.tag.rsplit("}", 1)[-1]: _text(n) for n in item}
        stamp = _date(fields.get("published") or fields.get("pubDate") or fields.get("date"))
        updated_only = not stamp and use_updated
        if updated_only:
            # Keep a time for discovery, never treat an edit as the release time.
            stamp = _date(fields.get("updated"))
        if not stamp:
            # A modification alone does not establish a first publication date
            # for ordinary RSS and Atom feeds.
            continue
        latest = max(latest, stamp) if latest else stamp
        if title and link and stamp and since < stamp <= until:
            summary = max((_summary(fields.get(key, "")) for key in ("description", "summary", "content", "encoded")),
                          key=len)
            rows.append({"title": title, "url": link, "discovery_only": updated_only,
                         "published_at": stamp.astimezone(CN).isoformat(timespec="seconds"),
                         "summary": summary, "feed": url})
    meta = {"matched": len(rows)}
    if latest and latest < until.astimezone(timezone.utc) and not rows:
        meta["warning"] = "feed_older_than_window_end"
    return rows, meta


def _tweet_from_entry(entry: dict) -> dict | None:
    content = entry.get("content") if isinstance(entry, dict) else None
    tweet = content.get("tweet") if isinstance(content, dict) else None
    if not isinstance(tweet, dict):
        return None
    text = str(tweet.get("full_text") or tweet.get("text") or "").strip()
    tweet_id = str(tweet.get("id_str") or tweet.get("id") or "").strip()
    created = str(tweet.get("created_at") or tweet.get("createdAt") or "").strip()
    user = tweet.get("user") if isinstance(tweet.get("user"), dict) else {}
    handle = str(user.get("screen_name") or user.get("handle") or "").strip()
    if not text or not tweet_id or not created or not handle:
        return None
    return {"text": text, "id": tweet_id, "created": created, "handle": handle}


def _rows_from_tweets(tweets, since: datetime, until: datetime, feed: str, default_handle: str = "") -> list[dict]:
    rows = []
    for tweet in tweets:
        if not isinstance(tweet, dict):
            continue
        text = str(tweet.get("text") or tweet.get("full_text") or "").strip()
        tweet_id = str(tweet.get("id") or tweet.get("id_str") or "").strip()
        created = str(tweet.get("createdAt") or tweet.get("created_at") or tweet.get("created") or "").strip()
        handle = str(tweet.get("handle") or default_handle).strip().lstrip("@")
        stamp = _date(created)
        if (not text or not tweet_id.isdigit() or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle)
                or not stamp or not (since < stamp <= until)):
            continue
        rows.append({"title": text.splitlines()[0].strip()[:240],
                     "url": f"https://x.com/{handle}/status/{tweet_id}", "handle": handle,
                     "published_at": stamp.astimezone(CN).isoformat(timespec="seconds"),
                     "summary": text[:800], "feed": feed})
    return rows


def _fetch_x_entries(url: str, since: datetime, until: datetime) -> list[dict]:
    handle = urlsplit(url).path.strip("/").split("/", 1)[0]
    if not _is_x_profile(url) or not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", handle):
        raise FeedError("invalid_profile")
    endpoint = f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{quote(handle)}?dnt=true&lang=en"
    html = _request_bytes(endpoint, attempts=3).decode("utf-8", errors="replace")
    match = _NEXT_DATA_RE.search(html)
    if not match:
        raise FeedError("timeline_unavailable")
    payload = json.loads(unescape(match.group(1)))
    entries = payload.get("props", {}).get("pageProps", {}).get("timeline", {}).get("entries")
    if not isinstance(entries, list):
        raise FeedError("timeline_unavailable")
    tweets = []
    for entry in entries:
        tweet = _tweet_from_entry(entry)
        if tweet:
            tweets.append({"text": tweet["text"], "id": tweet["id"], "created": tweet["created"], "handle": tweet["handle"]})
    if entries and not tweets:
        raise FeedError("timeline_unavailable")
    return _rows_from_tweets(tweets, since, until, url, handle)


def _tibo_archive(since, until):
    """Recover posts and replies by original X time, never the mirror's update time."""
    html = _request_bytes(TIBO_ARCHIVE).decode("utf-8")
    posts = []
    for article in re.findall(r'<article\b[^>]*>(.*?)</article>', html, re.S):
        link = re.search(r'href="https://x\.com/thsottiaux/status/([0-9]{18,20})"', article)
        stamp = re.search(r'<time\b[^>]*\bdatetime="([^"]+)"', article)
        body = re.search(r'<p class="tx-text">(.*?)</p>', article, re.S)
        if not (link and stamp and body):
            continue
        when = _date(stamp[1])
        # Reject a mismatched permalink or a mirror timestamp in place of
        # the post timestamp. X snowflakes encode creation time in ms.
        seconds = ((int(link[1]) >> 22) + 1288834974657) // 1000
        if when and int(when.timestamp()) == seconds:
            posts.append(dict(id=link[1], created=stamp[1], text=_summary(body[1])))
    if not posts:
        raise FeedError("timeline_unavailable")
    return _rows_from_tweets(posts, since, until, TIBO_ARCHIVE, "thsottiaux")


def _fetch_json_x_entries(url: str, since: datetime, until: datetime) -> tuple[list[dict], dict]:
    payload = json.loads(_request_bytes(url).decode("utf-8"))
    rows = []
    latest_tweet = None
    if not isinstance(payload, dict) or not isinstance(payload.get("x"), list):
        raise FeedError("invalid_x_feed")
    for profile in payload["x"]:
        if not isinstance(profile, dict):
            continue
        handle = str(profile.get("handle") or "").strip().lstrip("@")
        tweets = profile.get("tweets", [])
        for tweet in tweets if isinstance(tweets, list) else []:
            stamp = _date(str(tweet.get("createdAt") or tweet.get("created_at") or tweet.get("created") or "")) if isinstance(tweet, dict) else None
            if stamp and (latest_tweet is None or stamp > latest_tweet):
                latest_tweet = stamp
        rows.extend(_rows_from_tweets(tweets, since, until, url, handle))
    generated = _date(str(payload.get("generatedAt") or "")) if isinstance(payload, dict) else None
    meta = {}
    if generated:
        meta["generated_at"] = generated.astimezone(CN).isoformat(timespec="seconds")
        if generated < until and (not latest_tweet or latest_tweet <= generated):
            meta["warning"] = "feed_older_than_window_end"
    if latest_tweet:
        meta["latest_tweet_at"] = latest_tweet.astimezone(CN).isoformat(timespec="seconds")
        if latest_tweet < until.astimezone(timezone.utc) and not rows:
            meta["warning"] = "feed_older_than_window_end"
    if isinstance(payload, dict) and payload.get("errors"):
        meta["upstream_errors"] = len(payload["errors"]) if isinstance(payload["errors"], list) else 1
    return rows, meta


def _fetch_json_entries(url: str, since: datetime, until: datetime) -> tuple[list[dict], dict]:
    payload = json.loads(_request_bytes(url).decode("utf-8"))
    if isinstance(payload, dict):
        payload = payload.get("papers") or payload.get("data") or []
    if not isinstance(payload, list):
        raise FeedError("invalid_json_feed")
    rows = []
    latest = None
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        paper = entry.get("paper") if isinstance(entry.get("paper"), dict) else entry
        stamp = _date(paper.get("publishedAt"))
        if stamp and (latest is None or stamp > latest):
            latest = stamp
        paper_id = str(paper.get("id") or "").strip()
        title = str(entry.get("title") or paper.get("title") or "").strip()
        summary = str(entry.get("summary") or paper.get("summary") or "").strip()
        if not stamp or not paper_id or not title or not since < stamp <= until:
            continue
        rows.append({"title": title, "url": f"https://huggingface.co/papers/{paper_id}",
                     "published_at": stamp.astimezone(CN).isoformat(timespec="seconds"),
                     "summary": summary[:800], "feed": url})
    meta = {"matched": len(rows)}
    if latest and latest < until.astimezone(timezone.utc) and not rows:
        meta["warning"] = "feed_older_than_window_end"
    return rows, meta


def _annotate(rows: list[dict], spec: dict) -> list[dict]:
    return [dict(row, source_id=spec["id"], source_name=spec["name"], source_kind=_kind(spec),
                 source_tier=spec["tier"], source_priority=spec["priority"]) for row in rows]


def _safe_error(exc: Exception) -> str:
    if isinstance(exc, FeedError):
        return str(exc)
    if isinstance(exc, HTTPError):
        if exc.code == 429 or (exc.code == 403 and exc.headers and exc.headers.get("X-RateLimit-Remaining") == "0"):
            return "rate_limited"
        return f"http_{exc.code}"
    if isinstance(exc, ET.ParseError):
        return "invalid_xml"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json"
    return type(exc).__name__


def _github(url, since, until, *, paginate=False):
    releases = []
    seen = set()
    paged = paginate and re.fullmatch(r"https://api.github.com/repos/[\w.-]+/[\w.-]+/releases", url)
    page = 1
    while True:
        target = f"{url}?per_page=100&page={page}" if paged else url
        batch = json.loads(_request_bytes(target))
        if not isinstance(batch, list):
            raise FeedError("invalid_releases")
        urls = {r.get("html_url") for r in batch}
        if not urls - seen:
            break
        seen.update(urls)
        releases.extend(batch)
        if not paged or len(batch) < 100:
            break
        if not any((_date(r.get("published_at")) or since) > since for r in batch):
            break
        page += 1
    rows = []
    for release in releases:
        stamp = _date(release.get("published_at"))
        if release.get("draft") or not stamp or not since < stamp <= until:
            continue
        rows.append(dict(title=release.get("name") or release["tag_name"], url=release["html_url"],
                         published_at=stamp.astimezone(CN).isoformat(timespec="seconds"),
                         summary=(release.get("body") or "")[:16000], prerelease=bool(release.get("prerelease"))))
    return rows


_FETCH_ERRORS = (OSError, HTTPException, ET.ParseError, ValueError, KeyError, TypeError, AttributeError, OverflowError)


def fetch_board(spec):
    """Fetch the ranking alone. A board refresh never creates news candidates."""
    report = dict(id=spec["id"], name=spec["name"], kind=trending.KIND, count=0,
                  attempted_at=datetime.now(CN).isoformat())
    try:
        board = trending.normalize(spec)
        report["board_url"] = board["url"]
        html = _request_bytes(board["url"]).decode("utf-8", errors="replace")
        try:
            items, malformed = trending.parse(html, board["language"])
        except trending.UnknownLanguage as exc:
            raise FeedError("unknown_language") from exc
        except ValueError as exc:
            raise FeedError("invalid_trending_page") from exc
        items = list(items)
        report.update(ok=True, trending=dict(
            url=board["url"], since=board["since"], language=board["language"],
            fetched_at=datetime.now(CN).isoformat(timespec="seconds"),
            items=items, malformed=malformed), count=len(items))
        if malformed:
            report["warning"] = "incomplete_ranking"
    except _FETCH_ERRORS as exc:
        report.update(ok=False, error=_safe_error(exc))
    return report


def _trending_releases(spec, releases_for):
    report = fetch_board(spec)
    if not report["ok"]:
        return [], report
    board = report["trending"]
    rows, failures = [], {}
    checks = [(item, releases_for(f"https://api.github.com/repos/{item['repo']}/releases"))
              for item in board["items"]]
    for item, future in checks:
        repo = item["repo"]
        try:
            releases = future.result()
        except _FETCH_ERRORS as exc:
            failures[repo] = _safe_error(exc)
            continue
        for release in releases:
            try:
                link = release["url"]
                url_key(link)
                if not link.casefold().startswith(f"https://github.com/{repo}/releases/tag/".casefold()):
                    raise ValueError
            except (ValueError, TypeError, AttributeError):
                failures[repo] = "invalid_links"
                continue
            # Copy the release because another channel may track the same repository.
            info = dict(repo=repo, rank=item["rank"], since=board["since"],
                        language=board["language"], stars_period=item["stars_period"])
            rows.append(dict(release, title=f"{repo} · {release['title']}", trending=info))
    if failures:
        report.update(upstream_errors=len(failures), release_errors=failures)
    return rows, report


def _ordered(rows, watched):
    """Give each author a first pass before filling spare slots with more posts."""
    seen = {}
    def rank(row):
        handle = row.get("handle", "").lower()
        count = seen.get(handle, 0)
        seen[handle] = count + 1
        return count, handle not in watched

    rows.sort(key=lambda r: (r["published_at"], r["url"]), reverse=True)
    if any("handle" in row for row in rows):
        rows.sort(key=rank)
    return rows


def _fetch_source(spec, since, until, watched, releases_for):
    url, kind = spec["url"], _kind(spec)
    meta = {}
    if urlsplit(url).scheme not in {"https", "http"}:
        raise FeedError("invalid_url")
    if kind == "x":
        handle = urlsplit(url).path.strip("/").split("/", 1)[0].lower()
        tibo = handle == "thsottiaux" and _is_x_profile(url)
        try:
            rows = _fetch_x_entries(url, since, until)
        except _FETCH_ERRORS as exc:
            if _safe_error(exc) != "rate_limited" and not tibo:
                raise
            meta["upstream_error"] = _safe_error(exc)
            try:
                fallback_rows, fallback_meta = _fetch_json_x_entries(FOLLOW_BUILDERS_X_FEED, since, until)
                rows = [r for r in fallback_rows if r.get("handle", "").lower() == handle]
                meta.update(fallback_meta, fallback="follow-builders-x")
            except _FETCH_ERRORS as fallback_error:
                if not tibo:
                    raise
                rows = []
                meta["snapshot_error"] = _safe_error(fallback_error)
        if tibo:
            # The daily curated snapshot can be several hours behind even
            # when it contains a valid post. Union the timelines by permalink.
            try:
                extra = _tibo_archive(since, until)
            except _FETCH_ERRORS as exc:
                if "snapshot_error" in meta:
                    raise
                meta["warning"] = meta.get("warning", "tibo_archive_unavailable")
                meta["archive_error"] = _safe_error(exc)
            else:
                known = {r["url"].lower() for r in rows}
                recovered = [r for r in extra if r["url"].lower() not in known]
                rows.extend(recovered)
                meta["archive_recovered"] = len(recovered)
                if recovered or "snapshot_error" in meta:
                    meta["supplement"] = "codex-reset"
    elif kind == "json_x":
        rows, meta = _fetch_json_x_entries(url, since, until)
    elif kind == "json":
        rows, meta = _fetch_json_entries(url, since, until)
    elif kind == trending.KIND:
        return [], fetch_board(spec)
    elif kind == "github":
        rows = releases_for(url).result()
    elif kind in {"rss", "release"}:
        repo = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/releases\.atom", url, re.ASCII)
        if repo:
            # GitHub Atom's updated may change when assets are added after publication.
            api = f"https://api.github.com/repos/{repo[1]}/releases"
            try:
                rows = releases_for(api).result()
            except _FETCH_ERRORS as exc:
                rows, meta = _fetch_xml_entries(url, since, until, use_updated=True)
                for row in rows:
                    row["discovery_only"] = True
                meta.update(upstream_error=_safe_error(exc), fallback="github-atom-discovery")
        else:
            rows, meta = _fetch_xml_entries(url, since, until, use_updated=kind == "release")
    else:
        raise FeedError("unsupported_kind")
    valid = {}
    for row in rows:
        try:
            key = url_key(row["url"])
        except (ValueError, TypeError):
            meta["invalid_links"] = meta.get("invalid_links", 0) + 1
            continue
        row.pop("feed", None)
        valid.setdefault(key, row)
    if rows and not valid:
        raise FeedError("invalid_links")
    ordered = _ordered(list(valid.values()), watched)
    meta["matched"] = len(ordered)
    return _annotate(ordered, spec), meta


def fetch_entries(sources, since: datetime, until: datetime, limit: int | None = 80, *, statuses=None) -> list[dict]:
    """Collect independently. Callers may supply a per-run list for diagnostics."""
    specs = [_source_spec(s) for s in sources if not isinstance(s, dict) or s.get("enabled", True)]
    specs.sort(key=lambda spec: -spec["priority"])
    watched = {urlsplit(s["url"]).path.strip("/").lower(): s for s in specs if _kind(s) == "x"}
    groups = []
    reports = []
    # Share a bounded set of release requests across fixed sources and overlapping boards.
    pending = {}
    lock = Lock()
    with ThreadPoolExecutor(max_workers=3) as github, ThreadPoolExecutor(max_workers=6) as pool:
        def releases_for(url):
            with lock:
                if url not in pending:
                    pending[url] = github.submit(_github, url, since, until, paginate=limit is None)
                return pending[url]

        futures = [pool.submit(_fetch_source, s, since, until, watched, releases_for) for s in specs]
        for spec, future in zip(specs, futures):
            report = dict(id=spec["id"], name=spec["name"], kind=_kind(spec), count=0)
            try:
                found, meta = future.result()
                report.update(meta)
                report.setdefault("ok", True)
                groups.append((spec, report, found))
            except _FETCH_ERRORS as exc:
                report.update(ok=False, error=_safe_error(exc))
            reports.append(report)

    entries = _allocate(groups, watched, limit)
    if limit is not None:
        for row in entries:
            if row["source_kind"] in ("github", "release"):
                row["summary"] = row.get("summary", "")[:800]
    if statuses is not None:
        statuses.extend(reports)
    return entries


def _allocate(groups, watched, limit):
    """Resolve duplicate URLs before allocating slots. Never inherit a repost's timestamp."""
    primary, mentions = {}, {}

    def quality(row):
        return (not row["discovery_only"], row["source_tier"] in {"official", "release"},
                row["source_priority"], len(row.get("summary", "")))

    for _, _, rows in groups:
        for row in rows:
            row["discovery_only"] = discovery_only(row)
            account = watched.get(row.get("handle", "").lower())
            if account and not row["discovery_only"] and account["tier"] != "discovery":
                row["source_tier"] = account["tier"]
                row["source_priority"] = account["priority"]
            key = url_key(row["url"])
            mentions.setdefault(key, []).append(row["source_name"])
            if key not in primary or quality(row) > quality(primary[key]):
                primary[key] = row

    # Exhaust eligible news before using any spare capacity for discovery links.
    news, leads = [], []
    for spec, report, rows in groups:
        selected = [r for r in rows if primary[url_key(r["url"])] is r]
        for lead, queue in ((False, news), (True, leads)):
            eligible = [r for r in selected if r["discovery_only"] == lead]
            if eligible:
                queue.append((spec, report, iter(eligible)))
    entries = []
    for queue in (news, leads):
        while limit is None or len(entries) < limit:
            before = len(entries)
            for spec, report, rows in queue:
                if limit is not None and report["count"] >= spec["max_items"]:
                    continue
                row = next(rows, None)
                if row is None:
                    continue
                others = [name for name in dict.fromkeys(mentions[url_key(row["url"])]) if name != row["source_name"]]
                if others:
                    row["also_seen_in"] = others
                entries.append(row)
                report["count"] += 1
                if len(entries) == limit:
                    break
            if before == len(entries):
                break
    return entries


def collect_pool(sources, since: datetime, until: datetime, limit: int | None = 80) -> dict:
    statuses = []
    entries = fetch_entries(sources, since, until, limit=limit, statuses=statuses)
    return {"entries": entries, "statuses": statuses}
