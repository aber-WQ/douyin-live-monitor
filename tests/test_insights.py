import time
import unittest

from live_monitor.chat_board import ChatBoard
from live_monitor.performance import compare, club_days
from live_monitor.reporting import day_key, day_start
from live_monitor.vendor.douyin_proto import User
from live_monitor.watch_signals import WatchSignals
from monitor_fixture import fixture_monitor


class InsightChecks(unittest.TestCase):
    def test_filtered_identity_and_queued_cross_day(self):
        with fixture_monitor(gift=False) as (m, key):
            row = m.db.streamers()[0]
            b = ChatBoard(m.db)
            b.configure(key, True)
            t = int(time.time())
            b.observe(row, "11", "好", 1, t - 86400, User(id=10001, nick_name="old"))
            b.observe(row, "11", "好", 2, t - 86400)
            b.flush()
            for i in range(3):
                b.observe(row, "12", "好", i + 3, t, User(id=10001, nick_name="new"))
            for i in range(2):
                b.observe(
                    row, "12", "很好", i + 10, t, User(id=10002 + i, nick_name="same")
                )

            def read(view, q=""):
                return b.read(
                    key,
                    start_day=day_key(t - 86400),
                    end_day=day_key(t),
                    view=view,
                    query=q,
                )

            for _ in range(2):
                r = read("frequency")
                self.assertEqual(
                    (r["participants"], r["returning"], r["unidentified"], r["total"]),
                    (3, 1, 1, 7),
                )
                self.assertEqual(
                    (r["items"][0]["count"], r["items"][0]["top_count"]), (5, 4)
                )
                self.assertEqual(read("people")["items"][0]["text"], "很好")
                self.assertEqual(read("speakers")["items"][0]["nickname"], "new")
                self.assertEqual(read("speakers", "很")["participants"], 2)
                self.assertEqual(
                    [r["topic_count"] for r in read("daily")["items"]], [3, 2]
                )
                self.assertEqual(read("daily", "无匹配")["total"], 0)
                b.flush()

    def test_volume_threshold_is_not_daily_total(self):
        with fixture_monitor(gift=False) as (m, key):
            signals = WatchSignals(m.db)
            signals.configure(dict(enabled=True, keyword="你好", mentions=2, gift=500))
            b = ChatBoard(m.db)
            b.signals = signals
            row = dict(m.db.streamers()[0], room_id="101")
            b.configure(key, True)
            t = int(time.time())
            for mid, offset in [(1, -65), (2, -5), (2, -4)]:
                b.observe(row, "101", "你好", mid, t + offset)
            self.assertFalse(signals.flags(row, t))
            b.observe(row, "101", "你好", 3, t)
            signals.gift(key, "101", 499)
            self.assertEqual(
                signals.flags(row, t)["watch_signals"], dict(mentions=(t, 2))
            )
            signals.gift(key, "101", 501)
            self.assertEqual(signals.flags(row, t + 1)["watch_signals"]["gift"][1], 501)
            self.assertFalse(signals.flags(dict(row, room_id="102"), t + 1))
            self.assertFalse(signals.flags(row, t + 32))
            self.assertTrue(WatchSignals(m.db).config["enabled"])

    def test_same_period_no_partial_minute_or_cross_room(self):
        with fixture_monitor(gift=False) as (m, key):
            c = m.db.connection
            start = day_start(day_key(time.time())) - 86400
            for j in range(3):
                at = start - j * 86400
                c.execute(
                    """INSERT INTO audience_sessions(anchor_id,room_id,first_seen,last_live_at,detected_end_at,
                        online_seconds,online_weighted,online_peak,monitor_seconds,chat_count)
                        VALUES('900',?,?,?,?,?,?,?,?,?)""",
                    (
                        str(j),
                        at + 2,
                        at + 1000,
                        at + 1200,
                        100,
                        10000 + 100 * j,
                        120,
                        300,
                        12,
                    ),
                )
            c.execute(
                "INSERT INTO audience_daily_totals(anchor_id,day,sessions) VALUES('900',?,1)",
                (day_key(start),),
            )
            c.execute(
                "INSERT INTO audience_days(anchor_id,day,room_id) VALUES('900',?,'0')",
                (day_key(start),),
            )
            for minute, value in [
                (0, 500),
                (60, 100),
                (120, 50),
                (900, 300),
                (21600, 999),
            ]:
                c.execute(
                    """INSERT INTO audience_minutes(anchor_id,room_id,minute,seconds,weighted,online_peak,
                  monitor_seconds,chat_count) VALUES('900','0',?,60,?,?,60,1)""",
                    (start + minute, value * 60, value),
                )
            results = compare(c, [key, key])
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["reference"]["avg"], dict(value=101.5, mean=101.5, n=2))
            self.assertEqual(results[0]["sessions"][0]["chats"], 2.4)
            self.assertIsNone(results[0]["sessions"][0]["intensity"])
            self.assertIsNone(results[0]["sessions"][0]["diamonds"])
            self.assertEqual(compare(c, [key], minutes=15)[0]["sessions"][0]["avg"], 75)
            self.assertEqual(compare(c, [key], block=0)[0]["calendar"][0]["peak"], 500)

    def test_no_interpolation_of_club_snapshots(self):
        with fixture_monitor(gift=False) as (m, key):
            for offset, value in [(4, 50), (1, 70), (0, 69)]:
                m.db.save_fan_club_snapshot(
                    "900",
                    dict(
                        observed_at=time.time() - offset * 86400,
                        lit_members=value,
                        total_members=100,
                    ),
                )
            days = club_days(m.db.connection, "900")
            self.assertEqual(days[0]["change"], -1)
            self.assertNotIn("change", days[1])
