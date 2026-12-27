"""Compact, cached GitHub Trending snapshots for notification templates."""

import sqlite3

from . import config, trending

PERIOD_LABELS = {"daily": "日榜", "weekly": "周榜", "monthly": "月榜"}


def load_boards(root):
    try:
        boards = trending.public_boards(config.parse_settings(config.read_config(root)))
    except (OSError, sqlite3.Error, ValueError):
        # A missing or unreadable optional snapshot must not block the digest.
        return []
    ready = [board for board in boards if board["fetched_at"] and board["items"]]
    return [dict(board, items=[dict(row, url=repo_url(row)) for row in board["items"][:3]])
            for board in ready[:3]]


def label(board):
    return f"{PERIOD_LABELS[board['since']]} · {board['language'] or '全部语言'}"


def timestamp(board):
    stamp = board["fetched_at"][:16].replace("T", " ")
    return f"北京时间 {stamp}" + ("（上次成功快照）" if board["failed"] else "")


def repo_url(row):
    return "https://github.com/" + row["repo"]
