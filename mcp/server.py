#!/usr/bin/env python3
"""Read-only MCP server for the local Douyin live-monitor data.

Design constraints (see the v0.2.32.23 handover):
  * stdio JSON-RPC 2.0, newline-delimited messages on stdin/stdout;
    diagnostics go to stderr only.
  * Standard library ONLY. No pip install, no project imports, no packaging
    of the v0.2.32.23 portable build.
  * sqlite3 is opened with mode=ro + PRAGMA query_only=ON. No writes,
    no collection toggles, no login, no updater, no platform requests.
  * L0 tools return aggregate/non-identifying data. L1 (speaker identity)
    requires an explicit include_identity=true.
  * Tables are probed at runtime: chat_* tables only exist once the user
    enabled danmaku capture, so a missing table is a normal state.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SERVER_NAME = "live-monitor-readonly"
SERVER_VERSION = "0.2.32.30+mcp1"
PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
DEFAULT_PROTOCOL = "2024-11-05"
API_BASE = "http://127.0.0.1:8765"

# Columns that describe an individual viewer. Masked in free-form SQL
# results unless include_identity=true.
IDENTITY_COLUMNS = {
    "speaker_id", "display_id", "sec_uid", "nickname", "sender_key",
    "sender_name", "sender_level", "club_level", "club_state",
    "wealth_level", "avatar", "url",
}
IDENTITY_TABLES = {"chat_people", "chat_speakers", "entry_people", "profile_people", "profile_events"}

TABLE_NOTES = {
    "streamers": "监控列表主播。id 为本地标识，web_rid 为房间号字串，anchor_id 为平台主播 ID，enabled/removed 为开关与移除标记。",
    "snapshots": "10 秒采样的在线/人气/助力快照。at 为 Unix 秒（浮点），hour_start 为北京时间自然小时起点。online/popularity/supporters 为原生值，supporters_display 为展示文案。",
    "sessions": "按平台主播身份与真实房间识别的场次。monitor_started_at/last_seen/ended_at 为本地确认时间，不是平台实际开播/下播时间。",
    "gifts": "已成功入库的礼物明细。quantity 为数量，unit_diamonds 为当时已知单价钻石，observed_at/sent_at/updated_at 为 Unix 秒。sender_* 属于观众身份，默认不输出。",
    "settings": "本地配置，含 sender_salt 等敏感资料，不应作为分析数据源。",
    "chat_windows": "弹幕采集窗口：按主播、真实房间、北京时间自然日分桶，保留 7 天。仅在用户开启弹幕采集后产生。",
    "chat_counts": "窗口内公开文字弹幕及次数。body 为正文，times 为次数，first_at/last_at 为 Unix 秒。",
    "chat_people": "窗口内发言人的平台用户 ID 与昵称快照，另含 display_id(抖音号)、club_level(灯牌等级)、club_state(0未加入/1已点亮/2已加入未点亮/NULL未知)、wealth_level(财富等级)。属于 L1 身份数据。",
    "chat_speakers": "弹幕正文与发言人的关联发送次数。属于 L1 身份数据。",
    "chat_replay": "弹幕重放保护记录，不作为统计口径。",
    "entry_windows": "进场采集窗口：按主播、真实房间、北京时间自然日分桶，保留 7 天。仅在用户开启「采集进场用户」后产生。",
    "entry_people": "窗口内观测到的进场用户：平台用户 ID、昵称、抖音号、灯牌等级/三态、财富等级、times(进场消息观测次数)、首末时间。属于 L1 身份数据。",
    "entry_replay": "进场重放保护记录，不作为统计口径。",
    "profile_windows": "扩展画像采集窗口：按主播、真实房间、北京时间自然日分桶，保留 7 天。复用「采集进场用户」开关，不新增采集开关。",
    "profile_people": "窗口内用户的扩展原生属性：原有四列身份属性 + 开放编号(sec_uid)、短号、性别、签名、用户等级、经验值、城市、认证、关注/粉丝数、粉丝票、年龄区间、头像、粉丝团名称/徽章、其他主播灯牌、财富等级名称与钻石区间等。属于 L1 身份数据，旧行加列后保持 NULL。",
    "profile_events": "窗口内原生事件身份：关注/分享/点赞/加入粉丝团/升级/进场/贡献榜/席位/送礼人/收礼人/直播标题/富文本/表情/图片/艾特的人等。按(窗口,平台用户ID,类型,明细)去重，times 为观测次数。属于 L1 身份数据。",
    "profile_replay": "扩展画像重放保护记录，不作为统计口径。",
}

METRIC_NOTES = """数据口径与边界（务必遵守）：
1. 时间字段均为 Unix 秒；按北京时间(UTC+8)划分自然日/自然小时。
2. 未知一律保持未知，禁止用历史最大值、约数、下限或邻近场次倒推补齐。
3. 场观 UV/PV、音浪、平台实际开播/下播时间、精确粉丝总数无可靠来源，不得估算。
4. 弹幕统计以软件实际收到的有效公开文字为准，不含历史、审核中、对讲、仅自己可见消息；未开启采集期间无补录，保留期 7 天。
5. 灯牌等级/状态只在 anchor_id 与当前主播匹配时采信；财富等级仅为平台下发的等级整数，不代表实付或收入。
6. 礼物积分/钻石与 PK 积分、榜单助力相互独立，不可互相推算。
7. 进场消息（WebcastMemberMessage）是平台抽样下发，entry_people.times 为观测次数而非人数；逐档/分桶分布按平台用户 ID 去重后的人数统计，不代表全部进房观众或 UV/PV。同一人多次进出只计 1 人。
8. 扩展画像（profile_*）复用进场采集开关，属性以最新观测为准，不记录历史最高等级或变化轨迹；事件明细含正文类字段，仅在看板与导出中出现。
9. 本 MCP 只读：不写库、不触发采集、不调用平台接口、不导出文件；写操作请回到主程序界面。
10. AI 分析结果仅供查看，不作为财务、送礼人数或个人实付凭证。
"""


def log(message: str) -> None:
    print(f"[{SERVER_NAME}] {message}", file=sys.stderr, flush=True)


def resolve_db() -> Path | None:
    """Find monitor.db without assuming a fixed install path."""
    raw = None
    if "--data" in sys.argv:
        i = sys.argv.index("--data")
        if i + 1 < len(sys.argv):
            raw = sys.argv[i + 1]
    raw = raw or os.environ.get("LIVE_MONITOR_DATA")
    if raw:
        p = Path(raw).expanduser()
        if p.is_dir():
            p = p / "monitor.db"
        return p if p.is_file() else None
    here = Path(__file__).resolve().parent
    candidates = [
        here.parent / "data" / "monitor.db",
        Path.cwd() / "data" / "monitor.db",
        here.parent / "抖音直播监控" / "data" / "monitor.db",
        Path.cwd() / "抖音直播监控" / "data" / "monitor.db",
        here / "data" / "monitor.db",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def connect(path: Path) -> sqlite3.Connection:
    # Windows drive letters are fine in sqlite file: URIs; Chinese chars are fine too.
    uri = "file:" + path.resolve().as_posix() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=3000")
    if not hasattr(connect, "_deadline"):
        connect._deadline = time.monotonic() + 10
    conn.set_progress_handler(lambda: time.monotonic() > connect._deadline, 1000)
    return conn


def begin_query(seconds: float = 10) -> None:
    connect._deadline = time.monotonic() + seconds


def tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def have(conn: sqlite3.Connection, *names: str) -> bool:
    return set(names).issubset(tables(conn))


def columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def rows_to_dicts(rows: list[sqlite3.Row], mask: bool) -> list[dict]:
    if not rows:
        return []
    keys = rows[0].keys()
    masked = {k for k in keys if k in IDENTITY_COLUMNS} if mask else set()
    out = []
    for row in rows:
        item = {}
        for k in keys:
            v = row[k]
            item[k] = "[已隐藏·需 include_identity]" if k in masked and v is not None else v
        out.append(item)
    return out


def api_health() -> dict | None:
    try:
        with urllib.request.urlopen(API_BASE + "/api/health", timeout=0.6) as r:
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None


# ---------------------------------------------------------------- tools

def tool_overview(args: dict) -> str:
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db。请设置 LIVE_MONITOR_DATA 或使用 --data 指向 data 目录 / monitor.db 文件。"})
    with connect(path) as conn:
        begin_query()
        ts = tables(conn)
        info = {}
        for t in sorted(ts):
            try:
                info[t] = conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
            except sqlite3.Error as e:
                info[t] = f"读取失败: {e}"
        ranges = {}
        for t, col in (("snapshots", "at"), ("gifts", "observed_at"), ("chat_windows", "first_at")):
            if t in ts and col in columns(conn, t):
                lo, hi = conn.execute(f'SELECT min("{col}"), max("{col}") FROM "{t}"').fetchone()
                if lo is not None:
                    ranges[t] = {"first": lo, "last": hi,
                                 "first_bj": bj(lo), "last_bj": bj(hi)}
        health = api_health()
        return json_text({
            "database": str(path),
            "backend_version_from_api": (health or {}).get("version"),
            "main_program_running": health is not None,
            "main_program_pid": (health or {}).get("pid"),
            "tables": info,
            "time_ranges_unix_seconds": ranges,
            "missing_chat_tables": sorted({"chat_windows", "chat_counts", "chat_people", "chat_speakers"} - ts),
            "notes": "chat_* 表仅在开启弹幕采集后出现；缺失属正常状态，不代表数据损坏。",
        })


def bj(ts: float | None) -> str | None:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(ts) + 8 * 3600)) + " (北京时间)"


def tool_schema(args: dict) -> str:
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    with connect(path) as conn:
        begin_query()
        out = {}
        for t in sorted(tables(conn)):
            out[t] = {
                "columns": [{"name": r[1], "type": r[2], "notnull": bool(r[3])}
                            for r in conn.execute(f'PRAGMA table_info("{t}")')],
                "note": TABLE_NOTES.get(t, "未登记口径，使用前请核对源码，勿自行推断。"),
            }
        unknown = sorted(set(out) - set(TABLE_NOTES))
        return json_text({"tables": out, "unregistered_tables": unknown,
                          "identity_columns": sorted(IDENTITY_COLUMNS)})


def tool_list_anchors(args: dict) -> str:
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    with connect(path) as conn:
        begin_query()
        if not have(conn, "streamers"):
            return json_text({"error": "缺少 streamers 表"})
        where, params = [], []
        if args.get("include_removed") is not True:
            where.append("removed=0")
        if args.get("enabled_only"):
            where.append("enabled=1")
        sql = "SELECT id,web_rid,anchor_id,nickname,enabled,removed,created_at FROM streamers"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at"
        return json_text({"anchors": rows_to_dicts(conn.execute(sql, params).fetchall(), False)})


def resolve_anchor(conn: sqlite3.Connection, value: str) -> sqlite3.Row | None:
    if not value:
        return None
    row = conn.execute(
        "SELECT * FROM streamers WHERE id=? OR web_rid=? OR anchor_id=? OR nickname=? LIMIT 1",
        (value, value, value, value)).fetchone()
    if row:
        return row
    return conn.execute("SELECT * FROM streamers WHERE nickname LIKE ? LIMIT 1",
                        (f"%{value}%",)).fetchone()


def tool_anchor_summary(args: dict) -> str:
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    days = max(1, min(int(args.get("days", 7)), 90))
    anchor = args.get("anchor")
    try:
        since = float(args["since"]) if args.get("since") is not None else time.time() - days * 86400
        until = float(args["until"]) if args.get("until") is not None else time.time() + 86400
    except (TypeError, ValueError):
        return json_text({"error": "since/until 需为 Unix 秒数值"})
    cutoff = since
    with connect(path) as conn:
        begin_query()
        if not have(conn, "streamers"):
            return json_text({"error": "缺少 streamers 表"})
        rows = conn.execute("SELECT * FROM streamers WHERE removed=0").fetchall()
        if anchor:
            one = resolve_anchor(conn, str(anchor))
            rows = [one] if one else []
        out = []
        for r in rows:
            sid, aid = r["id"], r["anchor_id"]
            item = {"id": sid, "web_rid": r["web_rid"], "anchor_id": aid,
                    "nickname": r["nickname"], "enabled": bool(r["enabled"]), "days": days}
            if have(conn, "snapshots"):
                s = conn.execute(
                    "SELECT count(*), avg(online), max(online), avg(popularity), max(popularity),"
                    " max(supporters), min(at), max(at) FROM snapshots"
                    " WHERE streamer_id=? AND at>=? AND at<=?", (sid, cutoff, until)).fetchone()
                item["snapshots"] = {
                    "count": s[0], "avg_online": s[1], "peak_online": s[2],
                    "avg_popularity": s[3], "peak_popularity": s[4],
                    "max_supporters": s[5], "first": s[6], "last": s[7],
                    "first_bj": bj(s[6]), "last_bj": bj(s[7])}
                daily = conn.execute(
                    "SELECT date(at+8*3600,'unixepoch') AS bj_day,"
                    " count(*), avg(online), max(online), max(supporters)"
                    " FROM snapshots WHERE streamer_id=? AND at>=? AND at<=?"
                    " GROUP BY bj_day ORDER BY bj_day", (sid, cutoff, until)).fetchall()
                item["daily"] = [{"bj_day": d[0], "samples": d[1],
                                  "avg_online": d[2], "peak_online": d[3],
                                  "max_supporters": d[4]} for d in daily]
            if have(conn, "gifts"):
                g = conn.execute(
                    "SELECT count(*), sum(quantity), sum(quantity*unit_diamonds),"
                    " min(observed_at), max(observed_at) FROM gifts"
                    " WHERE streamer_id=? AND observed_at>=? AND observed_at<=?", (sid, cutoff, until)).fetchone()
                item["gifts"] = {"records": g[0], "quantity": g[1],
                                 "diamonds_if_known": g[2], "first": g[3], "last": g[4]}
            if have(conn, "sessions"):
                ss = conn.execute(
                    "SELECT count(*), sum(CASE WHEN ended_at IS NOT NULL THEN 1 ELSE 0 END)"
                    " FROM sessions WHERE streamer_id=? AND monitor_started_at>=?"
                    " AND monitor_started_at<=?", (sid, cutoff, until)).fetchone()
                item["sessions"] = {"observed": ss[0], "ended": ss[1]}
            if have(conn, "chat_windows", "chat_counts"):
                c = conn.execute(
                    "SELECT count(*), sum(b.times) FROM chat_windows w"
                    " JOIN chat_counts b ON b.window_id=w.id"
                    " WHERE w.anchor_id=? AND w.first_at>=? AND w.first_at<=?", (aid, cutoff, until)).fetchone()
                item["chat"] = {"distinct_texts": c[0], "total_messages": c[1]}
            out.append(item)
        return json_text({"anchor_count": len(out), "anchors": out,
                          "window": {"since": cutoff, "until": until,
                                     "since_bj": bj(cutoff), "until_bj": bj(until)},
                          "notes": "avg/peak 仅基于已保存的真实样本；gifts.diamonds_if_known 只在当时已知单价时成立；未知保持 null，不推算。"})


def tool_chat_ranking(args: dict) -> str:
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    with connect(path) as conn:
        begin_query()
        if not have(conn, "chat_windows", "chat_counts"):
            return json_text({"error": "尚无弹幕采集表（chat_windows/chat_counts）。需在主程序中开启该主播的弹幕采集。"})
        anchor = args.get("anchor")
        if not anchor:
            return json_text({"error": "必须提供 anchor（主播 id / web_rid / anchor_id / 昵称）"})
        one = resolve_anchor(conn, str(anchor))
        if not one:
            return json_text({"error": "未找到该主播"})
        aid = one["anchor_id"]
        limit = max(1, min(int(args.get("limit", 50)), 500))
        room = args.get("room_id")
        sql = ("SELECT b.body, sum(b.times) AS times, min(b.first_at) AS first_at,"
               " max(b.last_at) AS last_at, count(DISTINCT w.id) AS windows"
               " FROM chat_windows w JOIN chat_counts b ON b.window_id=w.id"
               " WHERE w.anchor_id=?")
        params: list = [aid]
        if room:
            sql += " AND w.room_id=?"
            params.append(str(room))
        if args.get("since"):
            try:
                sql += " AND b.last_at>=?"
                params.append(float(args["since"]))
            except (TypeError, ValueError):
                return json_text({"error": "since 需为 Unix 秒数值"})
        sql += " GROUP BY b.body ORDER BY times DESC, first_at ASC, b.body ASC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        return json_text({
            "anchor": {"id": one["id"], "anchor_id": aid, "nickname": one["nickname"]},
            "scope": {"room_id": room, "since": args.get("since"),
                      "note": "按主播汇总；跨午夜场次按实际接收时间归入相应自然日。同主播范围内相同文本合并。"},
            "count": len(rows), "ranking": rows_to_dicts(rows, False),
            "notes": "仅去除首尾空白并标准化 Unicode NFC；不含发言人身份，需要身份请用 get_speaker_profiles 并显式开启 include_identity。"})


def tool_entry_distribution(args: dict) -> str:
    """L0 aggregate only: distribution over de-duplicated entry viewers."""
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    with connect(path) as conn:
        begin_query(15)
        if not have(conn, "entry_windows", "entry_people"):
            return json_text({"error": "尚无进场采集表（entry_windows/entry_people）。需在主程序中开启该主播的「采集进场用户」。"})
        anchor = args.get("anchor")
        if not anchor:
            return json_text({"error": "必须提供 anchor（主播 id / web_rid / anchor_id / 昵称）"})
        one = resolve_anchor(conn, str(anchor))
        if not one:
            return json_text({"error": "未找到该主播"})
        days = max(1, min(int(args.get("days", 7)), 7))
        now = datetime.now(timezone(timedelta(hours=8))).date()
        start, end = (now - timedelta(days=days - 1)).isoformat(), now.isoformat()
        room = args.get("room_id")
        rows = conn.execute(
            """WITH raw AS (
                 SELECT p.speaker_id,p.club_level,p.club_state,p.wealth_level,p.times,
                        p.first_at,p.last_at,p.id
                   FROM entry_windows w JOIN entry_people p ON p.window_id=w.id
                  WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
               ), ordered AS (
                 SELECT *,ROW_NUMBER() OVER(PARTITION BY speaker_id ORDER BY last_at DESC,id DESC) rn FROM raw
               )
               SELECT speaker_id,
                      MAX(CASE WHEN rn=1 THEN club_level END) club_level,
                      MAX(CASE WHEN rn=1 THEN club_state END) club_state,
                      MAX(CASE WHEN rn=1 THEN wealth_level END) wealth_level,
                      SUM(times) times,MIN(first_at) first_at,MAX(last_at) last_at
                 FROM ordered GROUP BY speaker_id""",
            (one["anchor_id"], room, room, start, end),
        ).fetchall()
        buckets = [("≤30", 0, 30), ("31-40", 31, 40), ("41-50", 41, 50),
                   ("51-60", 51, 60), ("61-70", 61, 70), ("71-75", 71, 75)]
        wealth = {label: 0 for label, _, _ in buckets}
        club, states = {}, {"lit": 0, "unlit": 0, "none": 0, "unknown": 0}
        over = unknown = 0
        for r in rows:
            state = r["club_state"]
            states[{1: "lit", 2: "unlit", 0: "none"}.get(state, "unknown")] += 1
            level = r["club_level"] or 0
            if state in (1, 2) and level > 0:
                slot = club.setdefault(level, {"level": level, "n": 0, "lit": 0, "unlit": 0})
                slot["n"] += 1
                slot["lit"] += state == 1
                slot["unlit"] += state == 2
            w = r["wealth_level"]
            if w is None:
                unknown += 1
            elif w > 75:
                over += 1
            else:
                for label, lo, hi in buckets:
                    if lo <= w <= hi:
                        wealth[label] += 1
                        break
        return json_text({
            "anchor": {"id": one["id"], "anchor_id": one["anchor_id"], "nickname": one["nickname"]},
            "scope": {"room_id": room, "start_day": start, "end_day": end,
                      "note": "按北京时间自然日、7 天保留期；范围按平台用户 ID 再去重一次，属性取最新观测。"},
            "observations": sum(r["times"] for r in rows),
            "people": len(rows),
            "club_levels": [club[k] for k in sorted(club)],
            "club_states": states,
            "wealth_buckets": [{"label": label, "n": wealth[label]} for label, _, _ in buckets],
            "wealth_unknown": unknown,
            "wealth_over_75": over,
            "notes": "分布按去重人数，不按观测条数；无灯牌与未知不进入逐档。进场消息是平台抽样观测样本，不代表全部进房观众或 UV/PV；财富等级不作实付凭证。不含昵称/抖音号/平台 ID 等身份值。",
        })



def tool_profile_attributes(args: dict) -> str:
    """L0 aggregate only: attribute coverage and native event kinds, no identities."""
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    with connect(path) as conn:
        begin_query(15)
        if not have(conn, "profile_windows", "profile_people", "profile_events"):
            return json_text({"error": "尚无扩展画像表（profile_*）。需在主程序中开启该主播的「采集进场用户」。"})
        anchor = args.get("anchor")
        if not anchor:
            return json_text({"error": "必须提供 anchor（主播 id / web_rid / anchor_id / 昵称）"})
        one = resolve_anchor(conn, str(anchor))
        if not one:
            return json_text({"error": "未找到该主播"})
        days = max(1, min(int(args.get("days", 7)), 7))
        now = datetime.now(timezone(timedelta(hours=8))).date()
        start, end = (now - timedelta(days=days - 1)).isoformat(), now.isoformat()
        room = args.get("room_id")
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(profile_people)")
                if r["name"] not in {"id", "window_id", "speaker_id", "nickname",
                                      "times", "first_at", "last_at"}]
        select = ", ".join(f"MAX(CASE WHEN rn=1 THEN {c} END) {c}" for c in cols)
        raw = ", ".join(f"p.{c}" for c in cols)
        people = conn.execute(
            f"""WITH raw AS (
                   SELECT p.speaker_id,p.nickname,{raw},p.times,p.first_at,p.last_at,p.id
                     FROM profile_windows w JOIN profile_people p ON p.window_id=w.id
                    WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
                 ), ordered AS (
                   SELECT *,ROW_NUMBER() OVER(PARTITION BY speaker_id ORDER BY last_at DESC,id DESC) rn FROM raw
                 )
                 SELECT speaker_id,{select},SUM(times) times FROM ordered GROUP BY speaker_id""",
            (one["anchor_id"], room, room, start, end),
        ).fetchall()
        coverage = {c: sum(1 for r in people if r[c] is not None) for c in cols}
        buckets = [("≤30", 0, 30), ("31-40", 31, 40), ("41-50", 41, 50),
                   ("51-60", 51, 60), ("61-70", 61, 70), ("71-75", 71, 75)]
        wealth = {label: 0 for label, _, _ in buckets}
        club, states = {}, {"lit": 0, "unlit": 0, "none": 0, "unknown": 0}
        for r in people:
            state = r["club_state"] if "club_state" in cols else None
            states[{1: "lit", 2: "unlit", 0: "none"}.get(state, "unknown")] += 1
            level = r["club_level"] or 0
            if state in (1, 2) and level > 0:
                slot = club.setdefault(level, {"level": level, "n": 0, "lit": 0, "unlit": 0})
                slot["n"] += 1
                slot["lit"] += state == 1
                slot["unlit"] += state == 2
            w = r["wealth_level"]
            if w is None:
                continue
            for label, lo, hi in buckets:
                if lo <= w <= hi:
                    wealth[label] += 1
                    break
        events = conn.execute(
            """SELECT e.kind,COUNT(*) rows,SUM(e.times) times,
                      COUNT(DISTINCT CASE WHEN e.speaker_id<>'' THEN e.speaker_id END) people
                 FROM profile_windows w JOIN profile_events e ON e.window_id=w.id
                WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
                GROUP BY e.kind ORDER BY times DESC""",
            (one["anchor_id"], room, room, start, end),
        ).fetchall()
        return json_text({
            "anchor": {"id": one["id"], "anchor_id": one["anchor_id"], "nickname": one["nickname"]},
            "scope": {"room_id": room, "start_day": start, "end_day": end,
                      "note": "按北京时间自然日、7 天保留期；按平台用户 ID 去重，属性取最新观测。"},
            "observations": sum(r["times"] for r in people),
            "people": len(people),
            "attribute_coverage": coverage,
            "club_levels": [club[k] for k in sorted(club)],
            "club_states": states,
            "wealth_buckets": [{"label": label, "n": wealth[label]} for label, _, _ in buckets],
            "event_kinds": [{"kind": r["kind"], "rows": r["rows"],
                             "times": r["times"], "people": r["people"]} for r in events],
            "notes": "仅聚合，不含昵称/抖音号/平台 ID/明细等身份值；属性覆盖数为去重人数中该列非 NULL 的数量。扩展画像复用进场采集开关，事件明细含正文类字段，请妥善保管导出文件。",
        })


FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|vacuum|reindex|"
    r"load_extension|pragma|begin|commit|rollback|savepoint|trigger|view|index)\b", re.I)


def tool_query_readonly(args: dict) -> str:
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    sql = str(args.get("sql", "")).strip().rstrip(";").strip()
    if not sql:
        return json_text({"error": "sql 不能为空"})
    if ";" in sql or not re.match(r"^\s*(select|with|explain\s+select)\b", sql, re.I):
        return json_text({"error": "只允许单条 SELECT / WITH 查询"})
    if FORBIDDEN_SQL.search(sql):
        return json_text({"error": "语句包含被禁止的关键字；本接口只读且不允许 DDL/DML/PRAGMA。"})
    identity = args.get("include_identity") is True
    if not identity and re.search(r"\b(chat_people|chat_speakers|entry_people|profile_people|profile_events)\b", sql, re.I):
        return json_text({"error": "chat_people / chat_speakers / entry_people / profile_people / profile_events 属于 L1 身份表，需显式 include_identity=true；或使用聚合工具。"})
    limit = max(1, min(int(args.get("limit", 200)), 1000))
    params = args.get("params") or []
    if not isinstance(params, list) or len(params) > 32:
        return json_text({"error": "params 需为不超过 32 项的数组"})
    with connect(path) as conn:
        begin_query(15)
        try:
            cur = conn.execute(f"SELECT * FROM ({sql}) AS _q LIMIT ?", [*params, limit])
            rows = cur.fetchall()
        except sqlite3.Error as e:
            return json_text({"error": f"查询失败: {e}", "hint": "请用 get_schema 核对表名与列名。"})
        return json_text({"row_count": len(rows), "truncated": len(rows) == limit,
                          "identity_masked": not identity,
                          "rows": rows_to_dicts(rows, not identity)})


def tool_speaker_profiles(args: dict) -> str:
    if args.get("include_identity") is not True:
        return json_text({
            "error": "L1 身份数据默认关闭",
            "hint": "确认用途后显式传入 include_identity=true。返回内容含抖音号与平台用户 ID，请妥善保管，勿写入常规诊断或推送。"})
    path = resolve_db()
    if not path:
        return json_text({"error": "未找到 monitor.db"})
    with connect(path) as conn:
        begin_query()
        if not have(conn, "chat_people", "chat_windows"):
            return json_text({"error": "尚无弹幕发言人数据（需开启弹幕采集）"})
        anchor = args.get("anchor")
        if not anchor:
            return json_text({"error": "必须提供 anchor"})
        one = resolve_anchor(conn, str(anchor))
        if not one:
            return json_text({"error": "未找到该主播"})
        cols = set(columns(conn, "chat_people"))
        wanted = [c for c in ("speaker_id", "display_id", "nickname", "last_at",
                              "club_level", "club_state", "wealth_level") if c in cols]
        room = args.get("room_id")
        sql = ("SELECT p.*, w.anchor_id, w.room_id, w.day FROM chat_windows w"
               " JOIN chat_people p ON p.window_id=w.id WHERE w.anchor_id=?")
        params: list = [one["anchor_id"]]
        if room:
            sql += " AND w.room_id=?"
            params.append(str(room))
        sql += " ORDER BY p.last_at DESC LIMIT ?"
        params.append(max(1, min(int(args.get("limit", 200)), 1000)))
        rows = conn.execute(sql, params).fetchall()
        people = []
        for r in rows:
            item = {k: r[k] for k in wanted}
            item["anchor_id"], item["room_id"], item["day"] = r["anchor_id"], r["room_id"], r["day"]
            state = r["club_state"] if "club_state" in r.keys() else None
            item["club_state_text"] = {0: "未加入粉丝团", 1: "已点亮", 2: "已加入未点亮"}.get(state, "未知")
            people.append(item)
        if have(conn, "chat_counts", "chat_speakers"):
            s = conn.execute(
                "SELECT count(*), sum(s.times) FROM chat_windows w"
                " JOIN chat_counts b ON b.window_id=w.id"
                " JOIN chat_speakers s ON s.body_id=b.id WHERE w.anchor_id=?",
                (one["anchor_id"],)).fetchone()
            send_links = {"records": s[0], "times": s[1]}
        else:
            send_links = None
        return json_text({
            "anchor": {"id": one["id"], "anchor_id": one["anchor_id"], "nickname": one["nickname"]},
            "identity_enabled": True, "people": people, "send_links": send_links,
            "available_columns": sorted(cols),
            "club_state_legend": {"0": "未加入粉丝团", "1": "已点亮", "2": "已加入未点亮", "null": "未知"},
            "notes": "club_level/club_state 仅在 anchor_id 与当前主播一致时采信；wealth_level 仅为平台下发的等级整数，不代表实付或收入。旧数据（升级前）这四列为 NULL，不回填。"})


TOOLS = {
    "get_overview": (tool_overview, "数据概览：数据库位置、主程序是否在跑、各表行数、时间范围、弹幕表是否就绪。做分析前先调这个。",
                     {"type": "object", "properties": {}}),
    "get_schema": (tool_schema, "数据字典：所有表的列名、类型和口径说明。不确定字段含义时先查。",
                   {"type": "object", "properties": {}}),
    "list_anchors": (tool_list_anchors, "列出监控列表中的主播（本地 id、房间号、平台主播 ID、昵称、开关状态）。不含观众身份。",
                     {"type": "object", "properties": {
                         "enabled_only": {"type": "boolean", "description": "仅返回 enabled=1 的主播"},
                         "include_removed": {"type": "boolean", "description": "包含已移除主播，默认 false"}}}),
    "get_anchor_summary": (tool_anchor_summary, "主播汇总：在线/人气/助力均值与峰值、礼物数量与已知钻石、场次、弹幕条数，支持最近 N 天（默认 7，上限 90）。不含观众身份。",
                           {"type": "object", "properties": {
                               "anchor": {"type": "string", "description": "主播 id / web_rid / anchor_id / 昵称；省略则全部主播"},
                               "days": {"type": "integer", "description": "最近自然日数，1-90，默认 7；旧数据请用 since/until"},
                               "since": {"type": "number", "description": "可选，起始 Unix 秒，覆盖 days"},
                               "until": {"type": "number", "description": "可选，结束 Unix 秒，覆盖 days"}}}),
    "get_chat_ranking": (tool_chat_ranking, "弹幕文本频次榜（按主播合并相同文本，次数降序）。不含发言人身份。",
                         {"type": "object", "properties": {
                             "anchor": {"type": "string", "description": "必填，主播标识"},
                             "room_id": {"type": "string", "description": "可选，限定真实房间"},
                             "since": {"type": "number", "description": "可选，Unix 秒下限"},
                             "limit": {"type": "integer", "description": "1-500，默认 50"}},
                         "required": ["anchor"]}),
    "query_readonly": (tool_query_readonly, "受限只读 SQL：仅单条 SELECT/WITH，禁止 DDL/DML/PRAGMA，结果默认脱敏观众身份列，行数上限 1000。配合 get_schema 使用。",
                       {"type": "object", "properties": {
                           "sql": {"type": "string", "description": "单条 SELECT / WITH 语句，不要以分号结尾"},
                           "params": {"type": "array", "description": "可选的绑定参数数组，最多 32 项"},
                           "limit": {"type": "integer", "description": "1-1000，默认 200"},
                           "include_identity": {"type": "boolean", "description": "默认 false；true 才允许查询 chat_people/chat_speakers 并关闭脱敏"}},
                       "required": ["sql"]}),
    "get_entry_distribution": (tool_entry_distribution,
                             "L0 进场用户等级分布：观测条数、去重人数、灯牌逐档（已点亮/已加入未点亮）、三态、财富 6 桶。仅按去重人数聚合，不含任何身份值。",
                             {"type": "object", "properties": {
                                 "anchor": {"type": "string", "description": "必填，主播标识"},
                                 "room_id": {"type": "string", "description": "可选，限定真实房间"},
                                 "days": {"type": "integer", "description": "最近北京时间自然日数，1-7，默认 7"}},
                             "required": ["anchor"]}),
    "get_profile_attributes": (tool_profile_attributes,
                             "L0 扩展画像聚合：去重人数、各扩展属性列的覆盖数、灯牌逐档/三态、财富 6 桶、原生事件类型分布。不含任何身份值或明细文本。",
                             {"type": "object", "properties": {
                                 "anchor": {"type": "string", "description": "必填，主播标识"},
                                 "room_id": {"type": "string", "description": "可选，限定真实房间"},
                                 "days": {"type": "integer", "description": "最近北京时间自然日数，1-7，默认 7"}},
                             "required": ["anchor"]}),
    "get_speaker_profiles": (tool_speaker_profiles, "L1 身份数据：发言人的抖音号、灯牌等级/三态、财富等级。必须显式 include_identity=true，默认关闭。",
                             {"type": "object", "properties": {
                                 "anchor": {"type": "string", "description": "必填，主播标识"},
                                 "room_id": {"type": "string", "description": "可选，限定真实房间"},
                                 "limit": {"type": "integer", "description": "1-1000，默认 200"},
                                 "include_identity": {"type": "boolean", "description": "必须显式为 true"}},
                             "required": ["anchor", "include_identity"]}),
}


RESOURCES = {
    "monitor://schema": ("数据字典（运行时）", "application/json", lambda: tool_schema({})),
    "monitor://metrics": ("统计口径与边界", "text/plain", lambda: METRIC_NOTES),
    "monitor://overview": ("数据概览", "application/json", lambda: tool_overview({})),
}


# ---------------------------------------------------------------- dispatch

def result(req_id, value):
    return {"jsonrpc": "2.0", "id": req_id, "result": value}


def error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle(msg: dict):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return None
    method = msg.get("method")
    req_id = msg.get("id")
    if req_id is None and method and not method.startswith("notifications/"):
        # Some clients send unknown notifications without the prefix.
        return None
    params = msg.get("params") or {}
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else DEFAULT_PROTOCOL
        return result(req_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": "只读数据分析服务。先 get_overview + get_schema 了解数据；L1 身份数据默认关闭，需显式 include_identity=true。禁止写入与推算未知值。",
        })
    if method in ("notifications/initialized", "notifications/cancelled", "initialized"):
        return None
    if method == "ping":
        return result(req_id, {})
    if method == "tools/list":
        return result(req_id, {"tools": [
            {"name": name, "description": desc, "inputSchema": schema}
            for name, (_, desc, schema) in TOOLS.items()]})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in TOOLS:
            return result(req_id, {"content": [{"type": "text", "text": f"未知工具: {name}"}], "isError": True})
        try:
            text = TOOLS[name][0](args)
            return result(req_id, {"content": [{"type": "text", "text": text}]})
        except Exception as e:  # keep the stdio loop alive
            log(f"tool {name} failed: {e!r}")
            return result(req_id, {"content": [{"type": "text", "text": f"工具执行失败: {e}"}], "isError": True})
    if method == "resources/list":
        return result(req_id, {"resources": [
            {"uri": uri, "name": name, "description": name, "mimeType": mime}
            for uri, (name, mime, _) in RESOURCES.items()]})
    if method == "resources/read":
        uri = params.get("uri")
        if uri not in RESOURCES:
            return error(req_id, -32602, f"未知资源: {uri}")
        name, mime, fn = RESOURCES[uri]
        return result(req_id, {"contents": [{"uri": uri, "mimeType": mime, "text": fn()}]})
    return error(req_id, -32601, f"Method not found: {method}")


def main() -> int:
    # MCP stdio is UTF-8 by contract. On Windows the default console encoding
    # is cp936/GBK, which would corrupt Chinese text in JSON responses.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    log(f"start, db={resolve_db()}, python={sys.version.split()[0]}")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            log("invalid json line ignored")
            continue
        try:
            reply = handle(msg)
        except Exception as e:
            log(f"dispatch error: {e!r}")
            reply = error(msg.get("id") if isinstance(msg, dict) else None, -32603, "Internal error")
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False, default=str) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
