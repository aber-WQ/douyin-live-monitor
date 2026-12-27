from contextlib import closing
from pathlib import Path
import tempfile
import threading
import unittest

from live_monitor.collector import Monitor
from live_monitor.database import Database
from live_monitor.rank_history import RankHistory

HOUR = 1796346000


def board_row(anchor, at, popularity=0, supporters=0, room="870", **fields):
    return {
        "anchor_id": anchor, "room_id": room, "rank": 1, "nickname": "测试主播 " + anchor,
        "value": popularity, "value_at": at, "value_source": "full",
        "supporters": supporters, "supporters_at": at - 0.5, "supporters_source": "global",
        **fields,
    }


def frames(history):
    return [frame for _, group in history["series"][0]["buckets"] for frame in group]


class RankHistoryTests(unittest.TestCase):
    def test_shared_board_updates_archive_without_monitors_or_page(self):
        with tempfile.TemporaryDirectory() as directory, closing(Database(directory)) as db:
            monitor = Monitor.__new__(Monitor)
            monitor.lock = threading.RLock()
            monitor.rank_history = RankHistory(db)
            monitor.boards = {"popularity": [], "top100": [], "updated_at": None, "hour_start": None}
            at = HOUR + 12.75
            payload = {"_fetched_at": at, "_observation": {"stat_hour": HOUR, "received_at": at},
                       "ranks": [{"user": {"id_str": "201", "nickname": "未监控主播", "own_room": {"room_ids_str": ["810"]}},
                                  "rank": 1, "gap_description": "当前0人气值", "contributor_text": "0人助力"}]}
            full = {"values": {"810": 0}, "hour_start": HOUR, "hour_end": HOUR + 3600, "fetched_at": at - 1}
            monitor.update_boards(payload, {}, full)
            self.assertFalse(db.streamers())
            self.assertFalse(db.rank_trends(("201",), now=at + 1)["anchors"])
            monitor.flush_rank_history()
            history = db.rank_trends(("201",), now=HOUR + 2400)
            self.assertEqual(history["anchors"][0]["nickname"], "未监控主播")
            self.assertEqual(frames(history)[0][2][:3], [at - 1, 0, "当前0人气值"])
            self.assertEqual(frames(history)[0][3][:3], [at, 0, "0人助力"])

    def test_early_exact_zero_approximation_drop_return_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            with closing(Database(directory)) as db:
                recorder = RankHistory(db)
                start = HOUR + 2
                recorder.observe(HOUR, start, [board_row("200", start)])
                recorder.flush()
                recorder.observe(HOUR, start + 3, [board_row("200", start + 3, 58000,
                    supporters_approx="1.2万+人助力", supporters_approx_at=start+2.25)])
                recorder.observe(HOUR, start + 6, [])
                recorder.observe(HOUR, start + 9, [board_row("200", start + 9, 600000, 12200)])
                recorder.flush()
            with closing(Database(Path(directory))) as restored:
                result = restored.rank_trends(("200",), now=HOUR + 2400)
                self.assertEqual(result["from"], HOUR)
                readings = frames(result)
                self.assertEqual([sample[1] for sample in readings], ["870", "870", None, "870"])
                self.assertEqual(readings[1][3][0:2], [start + 2.25, "1.2万+人助力"])
                self.assertEqual(len(result["series"][0]["buckets"][0][1]), 3)
                resumed = RankHistory(restored)
                resumed.observe(HOUR, HOUR + 2400, [board_row("200", HOUR + 2400, 700000, 13000)])
                resumed.flush()
                changed = restored.rank_trends(("200",), after=HOUR+10, now=HOUR+2401)
                self.assertEqual(len(frames(changed)), 2)
                self.assertNotEqual(frames(changed)[-1][2][3], readings[-1][2][3])

    def test_source_break_only_affects_that_source_and_prune_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory, closing(Database(directory)) as db:
            recorder = RankHistory(db)
            first = HOUR + 31
            recorder.observe(HOUR, first, [board_row("201", first, 1000, 100)])
            recorder.discontinuity("full", first + 1)
            second = board_row("201", first + 2, 1000, 105, value_at=first)
            recorder.observe(HOUR, first + 2, [second])
            recorder.observe(HOUR, first + 4, [board_row("201", first + 4, 150000, 110)])
            recorder.flush()
            next_hour = HOUR+3600
            recorder.observe(next_hour, next_hour+1, [board_row("201", next_hour+1, 0, 0)])
            recorder.flush()
            previous = frames(db.rank_trends(("201",), hour=HOUR, now=next_hour+2))
            self.assertIsNone(previous[1][2])
            self.assertEqual(previous[0][3][3], previous[1][3][3])
            self.assertEqual([row[2][1] for row in frames(db.rank_trends(("201",), now=next_hour+2))], [0])
            db.prune_rank_history(HOUR+86400+40)
            count = db.connection.execute("SELECT COUNT(*) FROM rank_history_samples").fetchone()[0]
            self.assertEqual(count, 1)
            self.assertFalse(db.connection.execute("SELECT 1 FROM rank_history_anchors WHERE hour_start=?", (HOUR,)).fetchone())
            with self.assertRaises(ValueError):
                db.rank_trends(tuple(str(i) for i in range(1, 22)), now=next_hour+2)

    def test_rounded_supporter_sample_keeps_its_own_provider_and_break(self):
        with tempfile.TemporaryDirectory() as directory, closing(Database(directory)) as db:
            recorder = RankHistory(db)
            first = HOUR + 20
            recorder.observe(HOUR, first, [board_row('201', first, supporters=9900, supporters_provider='account')])
            recorder.observe(HOUR, first+3, [board_row('201', first+3, supporters=None,
                supporters_approx='4.7万人助力', supporters_approx_at=first+3,
                supporters_approx_source='global', supporters_approx_provider='account')])
            recorder.observe(HOUR, first+6, [board_row('201', first+6, supporters=None,
                supporters_approx='6.2万人助力', supporters_approx_at=first+6,
                supporters_approx_source='room', supporters_approx_provider='guest')])
            recorder.flush()
            exact, first_approx, second_approx = [frame[3] for frame in frames(db.rank_trends(('201',), now=first+7))]
            self.assertEqual(exact[3], first_approx[3])
            self.assertEqual(first_approx[1], '4.7万人助力')
            self.assertIs(first_approx[4], True)
            self.assertTrue(second_approx[3].endswith('/room/guest'))


if __name__ == "__main__":
    unittest.main()
