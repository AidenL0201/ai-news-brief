"""Edition identities and non-overlapping editorial windows."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo

CN = timezone(timedelta(hours=8), "Asia/Shanghai")
DAY = timedelta(days=1)
LABELS = {"morning": "早报", "evening": "晚报"}


def issue_key(issue):
    day = date.fromisoformat(issue["date"])
    edition = issue.get("edition", "morning")
    if not isinstance(edition, str) or edition not in LABELS:
        raise ValueError("edition 须为 morning 或 evening")
    return str(day) + ("-evening" if edition == "evening" else "")


def reissue_key(issue, batch):
    if not isinstance(batch, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", batch):
        raise ValueError("重发批次须为 1 至 48 位小写字母、数字或连字符，不能以连字符开头")
    return f"{issue_key(issue)}-reissue-{batch}"


def delivery_key(issue, folder):
    # New destinations need an ordinary claim. Only a confirmed previous
    # delivery can use a separate claim for an operator-authorized repeat.
    key = issue_key(issue)
    if issue.get("_revised") or "_reissue" in issue:
        try:
            if (folder / f"{key}.state").read_bytes() == b"sent":
                if "_reissue" in issue:
                    return reissue_key(issue, issue["_reissue"])
                return key + "-revised"
        except OSError:
            pass
    return key


def title(issue):
    prefix = "【测试】" if issue.get("_test_mode") else ""
    return prefix + "AI 前沿" + LABELS[issue.get("edition", "morning")]


def parse_time(value):
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("推送时间须为 24 小时制 HH:MM")
    return time.fromisoformat(value)


@dataclass(frozen=True)
class Slot:
    day: date
    edition: str
    due: datetime
    start: datetime
    end: datetime

    def metadata(self):
        return {"date": str(self.day), "edition": self.edition,
                "after": self.start.isoformat(), "through": self.end.isoformat()}

    @property
    def key(self):
        return issue_key(self.metadata())


class Schedule:
    def __init__(self, settings):
        mode = settings.schedule_mode
        if mode not in (*LABELS, "both"):
            raise ValueError("schedule.mode 须为 morning、evening 或 both")
        self.legacy = settings.legacy_schedule and mode == "morning"
        self.zone = CN if settings.schedule_timezone == "Asia/Shanghai" else ZoneInfo(settings.schedule_timezone)
        times = {"morning": parse_time(settings.schedule_time),
                 "evening": parse_time(settings.schedule_evening_time)}
        if mode == "both" and times["morning"] >= times["evening"]:
            raise ValueError("双报模式下早报时间须早于晚报")
        self.times = {k: v for k, v in times.items() if mode in (k, "both")}

    def slot(self, day, edition):
        def due(d, name):
            return datetime.combine(d, self.times[name], self.zone).astimezone(CN)

        def cutoff(d, name):
            # Preserve the original 07:30 cutoff for existing morning schedules.
            stamp = due(d, name)
            if self.legacy and self.zone == CN and self.times[name] >= time(7, 30):
                return stamp.replace(hour=7, minute=30)
            return stamp - timedelta(minutes=30)

        names = list(self.times)
        if edition not in names:
            raise ValueError("该版次未启用")
        i = names.index(edition)
        start = cutoff(day if i else day - DAY, names[i - 1])
        end = cutoff(day, edition)
        if start >= end:
            raise ValueError("早晚报截稿时间冲突，请调整推送时间")
        return Slot(day, edition, due(day, edition), start, end)

    def latest(self, now, *, scheduled=False, edition=None):
        day = now.astimezone(self.zone).date()
        days = (day,) if scheduled else (day + DAY, day, day - DAY)
        for d in days:
            for name in ([edition] if edition else reversed(self.times)):
                slot = self.slot(d, name)
                if (slot.due if scheduled else slot.end) <= now:
                    return slot
        return None
