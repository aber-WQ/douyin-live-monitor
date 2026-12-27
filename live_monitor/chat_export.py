"""CSV for the selected local chat view. Never retain a database reader during download."""

import csv
from datetime import datetime
import io
from tempfile import SpooledTemporaryFile

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .chat_board import EMPTY_PROFILE
from .reporting import TZ

CLUB_STATE_LABELS = {0: "未加入", 1: "已点亮", 2: "已加入未点亮"}


def safe_text(value):
    # CSV quoting alone cannot stop spreadsheets from evaluating a formula.
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().lstrip(
        "\ufeff"
    ).lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def profile_columns(profile):
    text, level, state, wealth = profile
    value = ""
    if text:
        safe = safe_text(text)
        value = safe if safe.startswith("'") else "'" + safe
    return [
        value,
        "" if level is None else str(level),
        CLUB_STATE_LABELS.get(state, "未知") if state is not None else "未知",
        "" if wealth is None else str(wealth),
    ]


def write_rows(writer, view, rows, names=None, text=None, profiles=None):
    profiles = profiles or {}
    speakers = view in ("speakers", "detail")
    if speakers:
        fields = [
            "平台用户ID（文本）", "发言人昵称", "抖音号", "灯牌等级", "灯牌状态", "财富等级",
        ]
        if view == "detail":
            fields.append("弹幕内容")
    elif view == "daily":
        fields = ["日期", "当日热词", "热词次数", "已识别发言人数"]
    elif view == "messages":
        fields = ["平台用户ID（文本）","弹幕内容"]
    elif view == "classic":
        fields = ["弹幕内容"]
    else:
        fields = ["弹幕内容", "已识别发言人数", "最高个人次数"]
    writer.writerow(
        ["序号", *fields, "次数", "首次收到（北京时间）", "最后收到（北京时间）"]
    )
    for i, row in enumerate(rows, 1):
        # LEFT JOIN returns one summary-only row when no records match.
        if row["n"] is None:
            continue
        if view == "detail":
            uid = row["speaker_id"]
            data = [
                "'" + uid,
                safe_text(row["nickname"]),
                *profile_columns(profiles.get(uid, EMPTY_PROFILE)),
                safe_text(text),
            ]
        elif view == "speakers":
            uid = row["label"]
            data = [
                "'" + uid,
                safe_text(names.get(uid, (0, ""))[1]),
                *profile_columns(profiles.get(uid, EMPTY_PROFILE)),
            ]
        elif view == "daily":
            data = [
                row["label"],
                safe_text(row["topic"]),
                row["topic_count"],
                row["people"],
            ]
        elif view == "messages":
            data = ["'"+text, safe_text(row["label"])]
        elif view == "classic":
            data = [safe_text(row["body"])]
        else:
            data = [safe_text(row["label"]), row["people"], row["top_count"]]
        times = [
            datetime.fromtimestamp(row[k], TZ).strftime("%Y-%m-%d %H:%M:%S")
            for k in ("first_at", "last_at")
        ]
        writer.writerow([i, *data, row["n"], *times])


def export_chat(board, identifier, query):
    # Larger files roll over to a temporary file removed when the transfer
    # finishes. The query finishes before we start sending any response bytes.
    output = SpooledTemporaryFile(max_size=2 * 1024 * 1024)
    try:
        stream = io.TextIOWrapper(output, encoding="utf-8-sig", newline="")
        writer = csv.writer(stream, quoting=csv.QUOTE_ALL)

        def export(view, rows, names=None, profiles=None):
            write_rows(writer, view, rows, names, query.speaker_id if view == "messages" else query.speakers_for, profiles)

        board.read(identifier, **query.model_dump(), export=export)
        stream.detach()
        output.seek(0)
        return StreamingResponse(
            iter(lambda: output.read(65536), b""),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="chat-board.csv"'},
            background=BackgroundTask(output.close),
        )
    except BaseException:
        output.close()
        raise
