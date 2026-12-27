"""CSV for the selected extended-attribute view. Never retain a database reader."""

import csv
from datetime import datetime
import io
from tempfile import SpooledTemporaryFile

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .chat_export import CLUB_STATE_LABELS, safe_text
from .profile_board import ACTIONS, KIND_LABELS
from .reporting import TZ

PEOPLE_FIELDS = (
    ("平台用户ID（文本）", None), ("昵称", "nickname"), ("抖音号", "display_id"),
    ("灯牌等级", "club_level"), ("灯牌状态", "club_state"), ("财富等级", "wealth_level"),
    ("开放编号", "sec_uid"), ("短号", "short_id"), ("性别", "gender"),
    ("签名", "signature"), ("用户等级", "user_level"), ("经验值", "experience"),
    ("城市", "city"), ("认证标识", "verified"), ("关注数", "following_count"),
    ("粉丝数", "follower_count"), ("粉丝票数量", "fan_ticket_count"),
    ("年龄区间", "age_range"), ("头像", "avatar_thumb"),
    ("粉丝团名称", "club_name"), ("粉丝团徽章", "club_badge"),
    ("其他主播灯牌", "prefer_club"), ("财富等级名称", "wealth_name"),
    ("总钻石数", "wealth_total_diamond"), ("当前钻石数", "wealth_now_diamond"),
    ("本级下限", "wealth_min_diamond"), ("本级上限", "wealth_max_diamond"),
    ("升级所需", "wealth_upgrade_need"), ("财富得分", "wealth_score"),
    ("开放ID", "open_id"),
)


def _value(row, key, name):
    if key is None:
        return "'" + str(row["uid"] or "")
    value = row.get(key)
    if name == "灯牌状态":
        return CLUB_STATE_LABELS.get(value, "未知") if value is not None else "未知"
    if value is None:
        return ""
    text = str(value)
    if name in ("抖音号", "开放编号", "短号", "开放ID") and text:
        safe = safe_text(text)
        return safe if safe.startswith("'") else "'" + safe
    return safe_text(text)


def write_rows(writer, rows, view):
    if view == "engagement":
        writer.writerow(["序号", "平台用户ID（文本）", "昵称", "抖音号", "有进场的场次", "进场次数",
                         *(KIND_LABELS[k] + "消息次数" for k in ACTIONS)])
        for i, r in enumerate(rows, 1):
            writer.writerow([i, "'" + r["uid"], safe_text(r.get("nickname", "")),
                             _value(r, "display_id", "抖音号"), r["rooms"], r["entry"],
                             *(r.get(k, "") for k in ACTIONS)])
    elif view == "people":
        writer.writerow(["序号", *(name for name, _ in PEOPLE_FIELDS),
                         "观测次数", "首次观测（北京时间）", "末次观测（北京时间）"])
        for i, row in enumerate(rows, 1):
            writer.writerow([
                i, *(_value(row, key, name) for name, key in PEOPLE_FIELDS),
                row["times"],
                datetime.fromtimestamp(row["first_at"], TZ).strftime("%Y-%m-%d %H:%M:%S"),
                datetime.fromtimestamp(row["last_at"], TZ).strftime("%Y-%m-%d %H:%M:%S"),
            ])
    else:
        writer.writerow(["序号", "平台用户ID（文本）", "昵称", "事件类型", "事件明细",
                         "次数", "首次观测（北京时间）", "末次观测（北京时间）"])
        for i, row in enumerate(rows, 1):
            writer.writerow([
                i, "'" + str(row["uid"] or ""), safe_text(row["nickname"] or ""),
                KIND_LABELS.get(row["kind"], row["kind"]),
                safe_text(row["detail"] or ""), row["times"],
                datetime.fromtimestamp(row["first_at"], TZ).strftime("%Y-%m-%d %H:%M:%S"),
                datetime.fromtimestamp(row["last_at"], TZ).strftime("%Y-%m-%d %H:%M:%S"),
            ])


def export_profile(board, identifier, query):
    # The query finishes before any response bytes are sent. Larger files roll
    # over to a temporary file removed when the transfer finishes.
    output = SpooledTemporaryFile(max_size=2 * 1024 * 1024)
    try:
        stream = io.TextIOWrapper(output, encoding="utf-8-sig", newline="")
        writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
        board.read(identifier, **query.model_dump(),
                   export=lambda rows, view: write_rows(writer, rows, view))
        stream.detach()
        output.seek(0)
        return StreamingResponse(
            iter(lambda: output.read(65536), b""),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="profile-board.csv"'},
            background=BackgroundTask(output.close),
        )
    except BaseException:
        output.close()
        raise
