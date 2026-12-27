"""GitHub Trending repository snapshots, kept separate from release timestamps."""
from html.parser import HTMLParser
import re
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import db

BASE = "https://github.com/trending"
KIND = "github_trending"
PERIODS = ("daily", "weekly", "monthly")


class UnknownLanguage(ValueError):
    """The upstream title did not confirm the requested language."""


def options(source):
    """Accept a GitHub Trending URL or explicit filters. Build only official URLs."""
    url = urlsplit(source.get("url") or BASE)
    path = re.fullmatch(r"/trending(?:/([^/]+))?/?", url.path)
    if url.scheme != "https" or url.netloc.lower() != "github.com" or not path or url.fragment:
        raise ValueError("请使用 GitHub Trending 仓库榜地址")
    args = parse_qs(url.query, keep_blank_values=True)
    if set(args) - {"since"} or len(args.get("since", [])) > 1:
        raise ValueError("热榜地址只支持 since 周期参数")
    since = source.get("since", args.get("since", ["daily"])[0])
    language = source.get("language", unquote(path[1] or ""))
    if since not in PERIODS:
        raise ValueError("热榜周期须为 daily、weekly 或 monthly")
    if not isinstance(language, str):
        raise ValueError("请填写有效的编程语言")
    language = language.strip().lower().replace(" ", "-")
    if (language and not re.fullmatch(r"[a-z0-9][a-z0-9.+#_-]{0,59}", language)) or language == "developers":
        raise ValueError("请填写 GitHub 编程语言标识，例如 python、c++ 或 c#")
    return since, language


def address(since, language):
    path = "/" + quote(language, safe="+") if language else ""
    return f"{BASE}{path}?since={since}"


def is_board(source):
    kind = str(source.get("kind") or "").strip().lower()
    return kind == KIND or (not kind and bool(re.match(
        r"^https://github\.com/trending(?:[/?]|$)", source.get("url") or "", re.I)))


def normalize(source):
    since, language = options(source)
    return dict(source, kind=KIND, since=since, language=language, url=address(since, language))


def configured(settings):
    """Collapse identical filters, retaining the largest requested board."""
    boards = {}
    if settings.source_pool_enabled:
        for source in settings.active_sources():
            if not source.get("enabled", True) or not is_board(source):
                continue
            spec = normalize(source)
            limit = int(source.get("max_items") or settings.source_pool_default_max_items)
            url = spec["url"]
            spec["max_items"] = max(boards.get(url, {}).get("max_items", 0), min(50, max(1, limit)))
            boards[url] = spec
    return boards


def public_boards(settings):
    """Only public GitHub fields may reach the reader, never channel or release diagnostics."""
    specs = configured(settings)
    stored = db.trending_boards(specs) if specs else {}
    boards = []
    for url, spec in specs.items():
        cached = stored.get(url, {})
        items = []
        for row in cached.get("items", []):
            if row["rank"] > spec["max_items"]:
                continue
            items.append({key: row.get(key) for key in
                          ("rank", "repo", "description", "language", "stars", "forks", "stars_period")})
        boards.append(dict(url=url, since=spec["since"], language=spec["language"], items=items,
                           fetched_at=cached.get("fetched_at"), failed=cached.get("failed", False),
                           unknown_language=cached.get("error") == "unknown_language",
                           incomplete=bool(cached.get("malformed"))))
    return boards


def _number(text):
    match = re.search(r"\d[\d,]*", text)
    return int(match[0].replace(",", "")) if match else None


class RepositoryList(HTMLParser):
    """Read only repository cards, ignoring login links and contributor profiles."""

    def __init__(self):
        super().__init__()
        self.items = []
        self.row = None
        self.seen = set()
        self.malformed = 0
        self.position = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article" and "Box-row" in (attrs.get("class") or "").split():
            self.position += 1
            self.row = dict(description="", language="", stars=None, forks=None, stars_period=None)
            self.heading = False
            self.field = None
        if self.row is None:
            return
        if tag in ("h1", "h2", "h3"):
            self.heading = True
        elif tag == "a":
            href = attrs.get("href") or ""
            if self.heading and re.fullmatch(r"/[A-Za-z0-9-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+", href):
                self.row["repo"] = href[1:]
            elif href.endswith("/stargazers"):
                self.field = "stars"
            elif href.endswith("/forks"):
                self.field = "forks"
        elif tag == "p":
            self.field = "description"
        elif attrs.get("itemprop") == "programmingLanguage":
            self.field = "language"

    def handle_data(self, data):
        if self.row is None:
            return
        if self.field in ("stars", "forks"):
            value = _number(data)
            if value is not None:
                self.row[self.field] = value
        elif self.field:
            self.row[self.field] += data
        elif re.search(r"\d\s+stars?\s+(today|this week|this month)", data):
            self.row["stars_period"] = _number(data)

    def handle_endtag(self, tag):
        if self.row is None:
            return
        if tag in ("h1", "h2", "h3"):
            self.heading = False
        if tag == "p" or (tag == "a" and self.field in ("stars", "forks")) or (
                tag == "span" and self.field == "language"):
            self.field = None
        if tag == "article":
            row, self.row = self.row, None
            if not row.get("repo"):
                self.malformed += 1
                return
            key = row["repo"].casefold()
            if key in self.seen:
                self.malformed += 1
            else:
                self.seen.add(key)
                row["rank"] = self.position
                row["description"] = " ".join(row["description"].split())[:500]
                row["language"] = row["language"].strip()[:60]
                row["url"] = "https://github.com/" + row["repo"]
                self.items.append(row)


def parse(html, language=""):
    # Unknown slugs can return HTTP 200 with unrelated rows and a blank language title.
    if language and re.search(r"<title>\s*Trending\s+repositories on GitHub\b", html, re.I):
        raise UnknownLanguage("GitHub 未识别该编程语言")
    parser = RepositoryList()
    parser.feed(html)
    parser.close()
    if not parser.items and (parser.position or not re.search(
            r"(?:There (?:are no|aren't any)|we don['’]t have any) trending repositories", html, re.I)):
        raise ValueError("无法识别 GitHub Trending 页面")
    return parser.items, parser.malformed
