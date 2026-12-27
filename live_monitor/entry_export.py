"""CSV for the selected local entry-board view. Never retain a database reader."""

import csv
from datetime import datetime
import io
from tempfile import SpooledTemporaryFile

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .chat_export import CLUB_STATE_LABELS, safe_text
from .reporting import TZ


def write_rows(writer, rows):
    writer.writerow([
        "序号", "平台用户ID（文本）", "进场用户昵称", "抖音号", "灯牌等级", "灯牌状态",
        "财富等级", "进场次数", "首次进场（北京时间）", "末次进场（北京时间）",
        "最近弹幕正文",
    ])
    for i, row in enumerate(rows, 1):
        uid = str(row["id"] or "")
        text = row.get("display_id") or ""
        safe = safe_text(text)
        display = (safe if safe.startswith("'") else "'" + safe) if text else ""
        body = safe_text(row.get("body") or "")
        writer.writerow([
            i, "'" + uid, safe_text(row["nickname"] or ""), display,
            "" if row["club_level"] is None else row["club_level"],
            CLUB_STATE_LABELS.get(row["club_state"], "未知") if row["club_state"] is not None else "未知",
            "" if row["wealth_level"] is None else row["wealth_level"],
            row["times"],
            datetime.fromtimestamp(row["first_at"], TZ).strftime("%Y-%m-%d %H:%M:%S"),
            datetime.fromtimestamp(row["last_at"], TZ).strftime("%Y-%m-%d %H:%M:%S"),
            body,
        ])


def export_entry(board, identifier, query):
    # The query finishes before any response bytes are sent. Larger files roll
    # over to a temporary file removed when the transfer finishes.
    output = SpooledTemporaryFile(max_size=2 * 1024 * 1024)
    try:
        stream = io.TextIOWrapper(output, encoding="utf-8-sig", newline="")
        writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
        board.read(identifier, **query.model_dump(), export=lambda rows: write_rows(writer, rows))
        stream.detach()
        output.seek(0)
        return StreamingResponse(
            iter(lambda: output.read(65536), b""),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="entry-board.csv"'},
            background=BackgroundTask(output.close),
        )
    except BaseException:
        output.close()
        raise
