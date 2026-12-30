"""Build a local, searchable AI morning digest from verified editorial drafts."""
from __future__ import annotations

import argparse
from datetime import date, datetime, time
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import db, editorial, feishu
from . import notify, config, notification_trending, trending
from .editions import CN, DAY, Schedule, issue_key, reissue_key, title, LABELS
from .feishu_card import DEFAULT_TEMPLATE, prepare_pages, TEMPLATES

ROOT = Path(__file__).resolve().parents[1]
CUTOFF = time(7, 30)
LOOKBACK = 14
TOPICS = ["大模型与多模态", "智能体与编程", "开源与研究", "机器人与具身智能",
          "芯片与算力", "行业应用", "投融资", "政策监管"]
FIELDS = {"title", "category", "summary", "impact", "source", "url", "published_at"}


def cutoff(day: date) -> datetime:
    return datetime.combine(day, CUTOFF, CN)


def current_day(now: datetime) -> date:
    local = now.astimezone(CN)
    return local.date() if local >= cutoff(local.date()) else local.date() - DAY


def issue_path(day: date, kind: str, edition="morning") -> Path:
    key = issue_key({"date": str(day), "edition": edition})
    suffix = "json" if kind == "archive" else "md"
    return ROOT / kind / f"{day:%Y/%m}" / f"{key}.{suffix}"


def read_json(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"{path.name} 须为 JSON 对象")
    return obj


def require_text(obj: dict, key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{key} 须为非空单行文字")
    return value.strip()


def url_key(url: str) -> str:
    p = urlsplit(url)
    if (p.scheme not in ("http", "https") or not p.hostname or p.username is not None
            or re.search(r'[\s<>"\\]', url) or p.port == 0):
        raise ValueError(f"非有效原文链接 {url}")
    keys = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")]
    return urlunsplit(("", p.netloc.lower().removeprefix("www."),
                       p.path.rstrip("/"), urlencode(sorted(keys)), ""))


def title_key(title: str) -> str:
    text = unicodedata.normalize("NFKC", title).casefold()
    return re.sub(r"[^\w.+#]", "", text)


def validate(obj: dict) -> dict:
    day = date.fromisoformat(require_text(obj, "date"))
    if str(day) != obj["date"]:
        raise ValueError("期号应为 YYYY-MM-DD")
    rows = obj.get("items")
    channels = obj.get("layout") == "channels"
    if not isinstance(rows, list):
        raise ValueError("items 应为数组")
    edition = obj.get("edition", "morning")
    issue = {"date": str(day), "items": []}
    if channels:
        issue["layout"] = "channels"
    issue_key(obj)
    end = cutoff(day) if edition == "morning" else cutoff(day).replace(hour=17)
    start = end - DAY
    if "after" in obj or "through" in obj:
        start, end = (datetime.fromisoformat(require_text(obj, k)) for k in ("after", "through"))
        if not start.tzinfo or not end.tzinfo or not start < end <= start + DAY * 2:
            raise ValueError("无效的截稿窗口")
        start, end = start.astimezone(CN), end.astimezone(CN)
        if abs((end.date() - day).days) > 1:
            raise ValueError("截稿时间与期号不符")
    if "edition" in obj or "through" in obj:
        issue.update(edition=edition, after=start.isoformat(), through=end.isoformat())
    if not rows or "note" in obj:
        issue["note"] = require_text(obj, "note")
    urls, titles = set(), set()
    for i, row in enumerate(rows, 1):
        try:
            if not isinstance(row, dict):
                raise ValueError("每条新闻须为对象")
            if channels:
                item = {key: require_text(row, key) for key in sorted((FIELDS - {"impact"}) | {"channel", "label"})}
                item["impact"] = require_text(row, "impact") if row.get("impact") else ""
                for key in ("original", "also"):
                    if key in row:
                        item[key] = require_text(row, key)
                if "paper_type" in row:
                    kind = require_text(row, "paper_type")
                    if kind not in editorial.PAPERS or not editorial.is_paper(item):
                        raise ValueError("论文公告类型无效")
                    item["paper_type"] = kind
            else:
                item = {key: require_text(row, key) for key in sorted(FIELDS)}
            if item["category"] not in TOPICS:
                raise ValueError(f"分类须选自 {'、'.join(TOPICS)}")
            stamp = datetime.fromisoformat(item["published_at"].replace("Z", "+00:00"))
            if stamp.tzinfo is None or not start < stamp <= end:
                raise ValueError(f"published_at 必须含时区，且在 {start} 之后至 {end} 之间")
            item["published_at"] = stamp.astimezone(CN).isoformat(timespec="seconds")
            if "evidence" in row:
                item["evidence"] = require_text(row, "evidence")
                url_key(item["evidence"])
            link, title = url_key(item["url"]), title_key(item["title"])
            if link in urls or (not channels and (not title or title in titles)):
                raise ValueError("无有效标题，或同一期标题、原文链接重复")
            urls.add(link)
            titles.add(title)
            issue["items"].append(item)
        except ValueError as exc:
            raise ValueError(f"第 {i} 条稿件有误，{exc}") from exc
    if "selection" in obj:
        if not channels:
            raise ValueError("精选索引仅支持按渠道归档的稿件")
        issue["selection"] = editorial.validate(obj["selection"], issue["items"])
    return issue


def load_issues() -> list[dict]:
    issues = []
    for path in sorted((ROOT / "archive").glob("*/*/*.json"), reverse=True):
        try:
            issue = validate(read_json(path))
            if issue_path(date.fromisoformat(issue["date"]), "archive", issue.get("edition", "morning")) != path:
                raise ValueError("归档路径与期号不符")
            issues.append(issue)
        except ValueError as exc:
            raise ValueError(f"请检查 {path}，{exc}") from exc
    return sorted(issues, key=issue_key, reverse=True)


def recent(day: date, issues: list[dict], edition="morning"):
    key = issue_key({"date": str(day), "edition": edition})
    for old in issues:
        if issue_key(old) != key and abs((day - date.fromisoformat(old["date"])).days) <= LOOKBACK:
            for item in old["items"]:
                entry = {"date": issue_key(old), "title": item["title"], "url": item["url"]}
                yield entry


def brief(day: date, issues: list[dict], slot=None) -> dict:
    slot = slot or Schedule(config.Settings(api_key="")).slot(day, "morning")
    previous = next((i for i in issues if issue_key(i) == slot.key), None)
    data = slot.metadata()
    if previous:
        data.update(after=previous.get("after", (cutoff(day)-DAY).isoformat()),
                    through=previous.get("through", cutoff(day).isoformat()))
    return {**data, "published": previous is not None,
            "draft": f"drafts/{slot.key}.json", "topics": TOPICS,
            "recent": list(recent(day, issues, slot.edition))}


def md(text: str) -> str:
    return re.sub(r"([\\\[\]<>*_~\x60|])", r"\\\1", text)


def markdown(issue: dict) -> str:
    if "selection" in issue:
        issue = editorial.for_delivery(issue)
    day = date.fromisoformat(issue["date"])
    start = datetime.fromisoformat(issue.get("after", (cutoff(day)-DAY).isoformat()))
    end = datetime.fromisoformat(issue.get("through", cutoff(day).isoformat()))
    lines = [f"# {title(issue)} · {day}", "",
             f"北京时间 {start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M} · 共 {len(issue['items'])} 条", ""]
    if issue.get("note"):
        lines += [md(issue["note"]), ""]
    channel = None
    for i, row in enumerate(issue["items"], 1):
        if row.get("channel"):
            if row["channel"] != channel:
                channel = row["channel"]
                lines += [f"## {md(channel)}", ""]
        elif i in (1, 4):
            lines += ["## 今日要闻" if i == 1 else "## 更多动态", ""]
        published = row["published_at"][:16].replace("T", " ")
        source = f"[{md(row['source'])}](<{row['url']}>)"
        if row.get("evidence"):
            source += f" · [补充依据](<{row['evidence']}>)"
        lines += [f"### {i:02} · {md(row['title'])}", "", md(row["summary"]), ""]
        if row.get("original") and row["original"] != row["summary"]:
            lines += [f"> {md(row['original'])}", ""]
        if row.get("impact"):
            lines += [f"**影响**　{md(row['impact'])}", ""]
        if row.get("also"):
            source += " · 同见 " + md(row["also"])
        lines += [f"{md(row.get('label', row['category']))} · {published} · {source}", ""]
    lines += ["[返回早报目录](../../../index.html)", ""]
    return "\n".join(lines)


def write_file(path: Path, text: str, *, new: bool = False):
    """Replace generated files atomically. Never overwrite an existing original."""
    data = text.encode("utf-8")
    if path.exists() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(data)
    try:
        if new:
            if os.name == "nt":
                temp.rename(path)  # Windows refuses to replace an existing target.
            else:
                os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def with_trending_view(template):
    fragment = (Path(__file__).parent / "templates" / "trending.html").read_text(encoding="utf-8")
    return template.replace("__TRENDING_VIEW__", fragment)


def write_reader(issues: list[dict], boards: list[dict]) -> None:
    template = (ROOT / "reader.html").read_text(encoding="utf-8-sig")
    if template.count("__NEWS_DATA__") != 1:
        raise ValueError("阅读页模板缺少唯一的数据占位符")
    payload = json.dumps({"topics": TOPICS, "issues": [editorial.with_selection(i) for i in issues],
                          "boards": boards}, ensure_ascii=False)
    page = with_trending_view(template).replace("__NEWS_DATA__", payload.replace("<", r"\u003c"))
    write_file(ROOT / "index.html", page)


def rebuild(issues: list[dict]) -> None:
    for issue in issues:
        write_file(issue_path(date.fromisoformat(issue["date"]), "daily", issue.get("edition", "morning")), markdown(issue))
    write_reader(issues, trending.public_boards(config.load_settings()))


def _reissue(issue: dict, batch: str, now: datetime) -> dict:
    # Reserve the whole batch before contacting any destination. Even a crash,
    # rejected webhook or later config change must not replay this request.
    receipt = ROOT / ".notify" / ".reissues" / (reissue_key(issue, batch) + ".json")
    receipt.parent.mkdir(parents=True, exist_ok=True)
    audit = {"issue": issue_key(issue), "batch": batch, "started": now.isoformat()}
    try:
        with receipt.open("x", encoding="utf-8") as handle:
            json.dump(dict(audit, status="pending"), handle)
    except FileExistsError:
        raise ValueError("该重发批次已登记，请核对回执，未重复发送") from None
    result = notify.deliver(ROOT, dict(issue, _reissue=batch))
    audit.update(finished=datetime.now(CN).isoformat(), **result)
    write_file(receipt, json.dumps(audit, ensure_ascii=False, indent=2) + "\n")
    return result


def publish(draft: Path, now: datetime, *, revised=False, reissue=None) -> dict:
    raw = read_json(draft)
    day = date.fromisoformat(require_text(raw, "date"))
    plan = Schedule(config.load_settings())
    # A missing edition always denotes a legacy morning draft.
    edition = raw.get("edition", "morning")
    key = issue_key(raw)
    issues = load_issues()
    previous = next((i for i in issues if issue_key(i) == key), None)
    if previous is None:
        expected = plan.slot(day, edition).metadata()
    else:
        expected = {"after": previous.get("after", (cutoff(day) - DAY).isoformat()),
                    "through": previous.get("through", cutoff(day).isoformat())}
    if "after" not in raw and "through" not in raw:
        raw.update(expected)
    issue = validate(raw)
    if any(issue[k] != expected[k] for k in ("after", "through")):
        raise ValueError("稿件窗口与期号不符，请使用 brief 中的 edition、after 和 through")
    if datetime.fromisoformat(issue["through"]) > now:
        raise ValueError("该期尚未到截稿时间")
    archive = issue_path(day, "archive", edition)
    if reissue is not None:
        if revised or not previous or not previous["items"] or key != plan.latest(now).key:
            raise ValueError("仅支持明确重发当期非空归档")
        if issue != {**expected, "edition": edition, **previous}:
            raise ValueError("重发稿件与归档不同，未发送")
        delivery = _reissue(previous, reissue, now)
        return {"date": issue["date"], "edition": edition, "count": len(issue["items"]),
                "already_published": True, "reissue": reissue, "notifications": delivery,
                "feishu": delivery, "daily": str(issue_path(day, "daily", edition)), "index": str(ROOT / "index.html")}
    replaced_empty = False
    if previous is not None:
        if issue != {**expected, "edition": edition, **previous}:
            # An empty archive contains no stories to protect. A later retry may
            # discover stories or may simply have a better explanation after a
            # transient feed/model failure, so let it replace the empty issue.
            if previous.get("items") == []:
                write_file(archive, json.dumps(issue, ensure_ascii=False, indent=2) + "\n")
                replaced_empty = True
            else:
                raise ValueError("该期已发布且稿件不同，保留原稿。请先核对差异")
    else:
        # Channel editions retain ongoing stories and distinct updates with identical titles.
        history = [] if issue.get("layout") == "channels" else list(recent(day, issues, edition))
        titles = {title_key(r["title"]): r["date"] for r in history}
        links = {url_key(r["url"]): r["date"] for r in history}
        for item in issue["items"]:
            match = titles.get(title_key(item["title"])) or links.get(url_key(item["url"]))
            if match:
                raise ValueError(f"标题或来源与 {match} 重复，请复核：{item['title']}")
        write_file(archive, json.dumps(issue, ensure_ascii=False, indent=2) + "\n", new=True)
    rebuild(load_issues())
    due = plan.latest(now, scheduled=True)
    if (previous is not None and not replaced_empty) or (key != plan.latest(now).key and (not due or key != due.key)):
        delivery = {"status": "skipped"}
    else:
        # Only an explicit operator invocation can mark a fresh archive as a
        # replacement. Neither draft JSON nor the scheduler controls this flag.
        delivery = notify.deliver(ROOT, dict(issue, _revised=True) if revised else issue)
    return {"date": issue["date"], "edition": edition, "count": len(issue["items"]), "already_published": bool(previous),
            "daily": str(issue_path(day, "daily", edition)), "index": str(ROOT / "index.html"),
            "feishu": delivery, "notifications": delivery}


def notify_command(action: str, day: date | None, edition="morning", *, test_mode=False,
                   draft=False, channel_id=None, include_trending=False) -> dict:
    if action == "check":
        return notify.check(ROOT)
    if day is None:
        raise ValueError("手动发送须指定 --date YYYY-MM-DD")
    key = issue_key({"date": str(day), "edition": edition})
    if draft:
        if not test_mode:
            raise ValueError("--draft 仅支持 --test")
        issue = validate(read_json(ROOT / "drafts" / f"{key}.json"))
        if issue_key(issue) != key:
            raise ValueError("草稿与指定期号或版次不符")
    else:
        issue = next((row for row in load_issues() if issue_key(row) == key), None)
        if not issue:
            raise ValueError("找不到对应的已发布简报")
    delivery = notify.deliver(ROOT, issue, test_mode=test_mode, channel_id=channel_id,
                              include_trending=include_trending)
    return {"date": issue["date"], "test_mode": test_mode, "source": "draft" if draft else "archive",
            "count": len(editorial.for_delivery(issue)["items"]), "notifications": delivery}


def feishu_command(action: str, day: date | None, edition=None, *, include_trending=False,
                   test_mode=False, reader_url=None) -> dict:
    if action == "check":
        config = feishu.settings(ROOT)
        return {"enabled": config["enabled"], "signed": bool(config.get("secret")),
                "template": config.get("template", DEFAULT_TEMPLATE) if config["enabled"] else None,
                "network": False}
    issues = load_issues()
    if day is not None and edition is None:
        edition = "morning"
    issue = next((row for row in issues if (day is None or row["date"] == str(day))
                  and (edition is None or row.get("edition", "morning") == edition)), None)
    if not issue:
        raise ValueError("找不到对应的已发布简报")
    if action == "send":
        if day is None:
            raise ValueError("手动发送须指定 --date YYYY-MM-DD")
        return {"date": issue["date"], "feishu": feishu.deliver(ROOT, issue, test_mode=test_mode)}
    # Mirror the first enabled Feishu destination without serializing its settings.
    configured = notify.channels(ROOT)
    options = (feishu.settings(ROOT) if configured is None else
               next((c for c in configured if c["type"] == "feishu" and c.get("enabled")), {}))
    if reader_url is None:
        reader_url = options.get("reader_url", "")
    issue = editorial.for_delivery(issue)
    cards = {}
    boards = notification_trending.load_boards(ROOT) if include_trending or options.get("include_trending") else ()
    for template in TEMPLATES:
        pages, actual = prepare_pages(issue, template, boards=boards, reader_url=reader_url)
        cards[template] = {"pages": [page["card"] for page in pages], "actual": actual,
                           "layout": issue.get("layout")}
    page = (Path(__file__).parent / "templates" / "feishu_preview.html").read_text(encoding="utf-8-sig")
    data = json.dumps(cards, ensure_ascii=False).replace("<", r"\u003c")
    path = ROOT / "feishu-preview.html"
    write_file(path, page.replace("__CARDS__", data))
    return {"date": issue["date"], "preview": str(path), "network": False}


def main():
    parser = argparse.ArgumentParser(description="每日 AI 前沿简报")
    commands = parser.add_subparsers(dest="action", required=True)
    info = commands.add_parser("brief", help="获取最近一期截稿窗口、分类和近期标题")
    info.add_argument("--date", type=date.fromisoformat, help="指定期号 YYYY-MM-DD")
    commands.add_parser("trending", help="仅刷新 GitHub 热榜及离线阅读页")
    commands.add_parser("collect", help="只采集当期新闻池，不调用模型")
    pool = commands.add_parser("pool", help="查看当期新闻池及最近批次")
    pool.add_argument("--batch", type=int)
    compose = commands.add_parser("compose", aliases=["select"], help="按渠道整理整批新闻，生成草稿")
    compose.add_argument("--batch", type=int, required=True)
    submit = commands.add_parser("publish", help="校验并发布一份 JSON 草稿")
    submit.add_argument("draft", type=Path)
    commands.add_parser("rebuild", help="从原稿恢复 Markdown 日报和阅读页")
    commands.add_parser("sync", help="将最近两期归档同步到 SQLite")
    notice = commands.add_parser("notify", help="检查通知渠道或手动推送已发布简报")
    notice_actions = notice.add_subparsers(dest="operation", required=True)
    notice_actions.add_parser("check", help="检查通知渠道配置，不联网")
    notice_send = notice_actions.add_parser("send", help="向已启用的通知渠道发送一份已发布简报")
    notice_send.add_argument("--date", type=date.fromisoformat, required=True)
    notice_send.add_argument("--test", action="store_true", help="测试发送，不读取或写入生产防重标记")
    notice_send.add_argument("--draft", action="store_true", help="仅测试：读取指定期号的草稿而非归档")
    notice_send.add_argument("--channel", help="仅测试：指定一个已启用的渠道 ID")
    notice_send.add_argument("--include-trending", action="store_true", help="仅测试：本次附带缓存的 GitHub 热榜")
    robot = commands.add_parser("feishu", help="飞书机器人配置、离线预览和手动推送")
    actions = robot.add_subparsers(dest="operation", required=True)
    actions.add_parser("check", help="只检查本地设置，不联网")
    preview = actions.add_parser("preview", help="离线预览三种模板，默认最近一期")
    preview.add_argument("--date", type=date.fromisoformat)
    preview.add_argument("--include-trending", action="store_true", help="在预览中附上本地热榜快照")
    preview.add_argument("--reader-url", help="仅在预览中指定公开阅读页地址")
    send = actions.add_parser("send", help="向已启用的机器人实际发送一份已发布简报")
    send.add_argument("--date", type=date.fromisoformat, required=True)
    send.add_argument("--test", action="store_true", help="测试发送，不读取或写入生产防重标记")
    for command in (info, notice_send, preview, send):
        command.add_argument("--edition", choices=LABELS)
    args = parser.parse_args()
    now = datetime.now(CN)
    if args.action == "brief":
        plan = Schedule(config.load_settings())
        latest = plan.latest(now)
        name = args.edition or latest.edition
        slot = plan.slot(args.date, name) if args.date else plan.latest(now, edition=name)
        output = brief(slot.day, load_issues(), slot)
    elif args.action == "trending":
        from . import service
        db.init()
        result = service.refresh_trending()
        write_reader(load_issues(), result["boards"])
        output = {"boards": [dict(url=b["url"], count=len(b["items"]), fetched_at=b["fetched_at"])
                             for b in result["boards"]], "errors": result["errors"], "index": str(ROOT / "index.html")}
    elif args.action in {"collect", "pool", "compose", "select"}:
        from . import service
        db.init()
        if args.action == "collect":
            output = service.collect(now=now)
        elif args.action in {"compose", "select"}:
            output = service.compose_batch(args.batch, now=now)
        else:
            batches = db.recent_source_pools()
            key = Schedule(config.load_settings()).latest(now).key
            batch_id = args.batch if args.batch is not None else next(
                (b["id"] for b in batches if b["issue_key"] == key), None)
            output = {"batch": db.source_pool(batch_id) if batch_id is not None else None, "batches": batches}
    elif args.action == "publish":
        output = publish(args.draft, now)
    elif args.action == "feishu":
        output = feishu_command(args.operation, getattr(args, "date", None), getattr(args, "edition", None),
                                include_trending=getattr(args, "include_trending", False),
                                reader_url=getattr(args, "reader_url", None),
                                test_mode=getattr(args, "test", False))
    elif args.action == "notify":
        output = notify_command(args.operation, getattr(args, "date", None), getattr(args, "edition", None) or "morning",
                                test_mode=getattr(args, "test", False), draft=getattr(args, "draft", False),
                                channel_id=getattr(args, "channel", None),
                                include_trending=getattr(args, "include_trending", False))
    elif args.action == "sync":
        db.init()
        output = {"synced": db.sync_issues(load_issues(), limit=2, before=Schedule(config.load_settings()).latest(now).key), "database": str(db.DB_PATH)}
    else:
        issues = load_issues()
        rebuild(issues)
        output = {"issues": len(issues), "index": str(ROOT / "index.html")}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if args.action == "trending" and output["errors"]:
        sys.exit(1)
    if args.action == "feishu" and args.operation == "send" and output["feishu"]["status"] not in ("sent", "already_sent"):
        sys.exit(1)
    if args.action == "notify" and args.operation == "send" and output["notifications"]["status"] not in ("sent", "already_sent"):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        print(f"操作未完成，{exc}", file=sys.stderr)
        sys.exit(1)
