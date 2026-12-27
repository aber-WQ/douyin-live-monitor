import unittest, tempfile, time
from unittest.mock import patch
from live_monitor.gift_wire import (
    GiftCommon,
    GiftUser,
    AccountingGift,
    AccountingGiftMessage,
)
from live_monitor.database import Database


class GiftPackTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(folder.name)
        self.addCleanup(self.db.close)
        self.key = self.db.add_streamer(
            dict(
                web_rid="1001",
                anchor_id="900",
                nickname="test",
                url="https://live.douyin.com/1001",
            )
        )
        self.time = time.time() - 10
        self.i = 0

    def send(
        self,
        n=100,
        rep=1,
        group=1,
        end=0,
        send=-3,
        created=-2,
        cutoff=None,
        mid=None,
        user=11,
        room=801,
        to=900,
        total=None,
        gid=860,
        cumulative=None,
    ):
        self.i += 1
        mid = mid or self.i
        m = AccountingGiftMessage(
            common=GiftCommon(
                room_id=room,
                msg_id=mid,
                create_time=round(1000 * (time.time() + created)),
            ),
            send_time=round(1000 * (time.time() + send)) if send is not None else 0,
            user=GiftUser(id=user),
            to_user=GiftUser(id=to),
            gift_id=gid,
            gift=AccountingGift(id=gid, name="fixture", diamond_count=9),
            group_id=group,
            repeat_count=n * rep if cumulative is None else cumulative,
            combo_count=rep,
            group_count=n,
            total_count=n * rep if total is None else total,
            repeat_end=end,
        )
        return self.db.gift(
            self.key,
            "801",
            AccountingGiftMessage().parse(bytes(m)),
            mid,
            self.time,
            "900",
            intent_since=cutoff or self.time,
            project=True,
        )

    def test_batched(self):
        self.assertEqual(
            [
                self.send(999, gid=3992),
                self.send(999, gid=3992, end=1),
                self.send(999, gid=3992, mid=1),
            ],
            [999, 0, 0],
        )

    def test_end_only_and_late(self):
        self.assertEqual(
            [self.send(100, end=1), self.send(100), self.send(100, end=1)], [100, 0, 0]
        )

    def test_chain(self):
        self.assertEqual(
            [self.send(10, k) for k in [1, 2, 4, 3, 4, 5]], [10, 10, 20, 0, 0, 10]
        )

    def test_resume(self):
        with patch("time.time", return_value=time.time() - 5):
            self.assertEqual(self.send(), 100)
        cutoff = time.time() - 4
        self.assertEqual(self.send(rep=3, cutoff=cutoff), 0)
        self.assertEqual(self.send(rep=4, cutoff=cutoff), 100)

    def test_mid_chain(self):
        self.assertEqual([self.send(10, k) for k in [5, 5, 6]], [0, 0, 10])

    def test_late_end_after_resume_does_not_count_paused_send(self):
        cutoff = time.time() - 4
        self.assertEqual(self.send(66, send=-5, end=1, cutoff=cutoff), 0)
        self.assertEqual(self.send(66, rep=2, cutoff=cutoff), 66)
        self.assertEqual(self.send(1314, group=2, cutoff=cutoff), 1314)
        self.assertEqual(self.db.last_gift_pack(), ("confirmed_pack", 1314))
        self.assertEqual(self.send(1314, group=2, end=1, cutoff=cutoff), 0)
        self.assertIsNone(self.db.last_gift_pack())

    def test_session_start_is_stricter_than_older_user_intent(self):
        self.assertEqual(self.send(66, send=-11, cutoff=self.time - 30), 0)
        self.assertEqual(self.db.last_gift_pack(), ("initial_baseline", 66))

    def test_no_proof(self):
        for group, k in enumerate(
            [
                dict(send=None),
                dict(send=-20),
                dict(send=60),
                dict(total=6),
                dict(room=999),
                dict(to=999),
                dict(created=-50),
            ],
            1,
        ):
            self.assertEqual(self.send(group=group, **k), 0)

    def test_upgrade(self):
        self.db.legacy_message_rooms.add("801")
        self.assertEqual(self.send(), 0)

    def test_offset(self):
        self.assertEqual(self.send(send=None), 0)
        self.assertEqual(self.send(), 0)
        self.assertEqual(self.send(rep=2), 100)

    def fixed_clock(self):
        clock = patch("time.time", return_value=int(time.time() // 60) * 60 + 35)
        self.addCleanup(clock.stop)
        mock = clock.start()
        self.time = time.time() - 10
        return mock

    def test_late_first_pack_releases_only_proven_baseline(self):
        self.fixed_clock()
        first = dict(n=11, rep=10, total=11, cumulative=111, mid=332)
        earlier = dict(n=100, send=-6, end=1, created=-1, mid=391)
        self.assertEqual(self.send(**first), 0)
        self.assertEqual(self.send(**earlier), 111)
        self.assertEqual(self.db.last_gift_pack(), ("verified_late_first", 111))
        self.assertEqual([self.send(**first), self.send(**earlier)], [0, 0])
        self.assertEqual(self.send(11, 11, cumulative=122, total=11), 11)
        for table in ("gifts", "daily_gifts", "rollup_parts", "pending_gift_minutes"):
            self.assertEqual(self.db.connection.execute(
                "SELECT SUM(quantity) FROM " + table
            ).fetchone()[0], 122)
        self.assertEqual(self.send(1, 2, total=1, group=2), 0)
        self.assertEqual(self.send(1, send=-6, end=1, group=2), 2)

    def test_late_first_requires_proof_and_same_intent(self):
        clock = self.fixed_clock()
        for group, invalid in enumerate([
            dict(send=None), dict(send=-12), dict(send=-3), dict(total=2),
            dict(end=0), dict(cutoff=self.time+1), dict(mid=100), dict(n=2),
        ], 1):
            self.assertEqual(self.send(1, 2, group=group, total=1, mid=100*group), 0)
            opts = dict(n=1, send=-6, end=1, group=group, mid=100*group+1)
            if "mid" in invalid:
                invalid["mid"] = 100*group
            self.assertEqual(self.send(**{**opts, **invalid}), 0)
        self.assertEqual(self.send(1, 2, total=1, group=9), 0)
        clock.return_value += 11
        self.assertEqual(self.send(1, send=-17, created=-10, end=1, group=9), 0)

    def test_independent_single_needs_matching_terminal_in_either_order(self):
        self.fixed_clock()
        for group, reverse in enumerate([False, True], 1):
            def emit(**kw):
                return self.send(1, group=group, total=1, **kw)

            self.assertEqual(emit(send=-8, created=-7), 1)
            self.assertEqual(emit(rep=2, send=-5, created=-4), 1)
            pair = [dict(rep=2, send=-5, created=-2, end=1), dict(send=-2.2, created=-1)]
            if reverse:
                pair.reverse()
            self.assertEqual([emit(**p) for p in pair], [0, 1])
            self.assertEqual(self.db.last_gift_pack(), ("verified_new_single", 1))
            self.assertEqual([emit(**p) for p in pair], [0, 0])
            self.assertEqual(emit(rep=3, send=-1, created=0), 0)

    def test_replays_and_counter_drops_do_not_split_a_chain(self):
        self.fixed_clock()
        for group, change in enumerate([
            dict(send=-8), dict(send=-5), dict(send=None), dict(created=-3),
            dict(cutoff=self.time+1), dict(total=2), dict(mid=10),
        ], 1):
            self.assertEqual(self.send(1, group=group, mid=group*10, send=-8, created=-7), 1)
            self.assertEqual(self.send(1, 2, group, total=1, send=-5, created=-4, mid=group*10+1), 1)
            opts = dict(group=group, send=-2.2, created=-1, mid=group*10+2)
            if "mid" in change:
                change["mid"] = group*10
            self.assertEqual(self.send(1, **{**opts, **change}), 0)
            self.assertEqual(self.send(1, 2, group, end=1, total=1, send=-5, mid=group*10+3), 0)

    def test_baseline_recovery_never_crosses_minute_or_midnight(self):
        clock = self.fixed_clock()
        clock.return_value = (int(time.time() + 28800) // 86400)*86400 - 28800 + 4
        self.time = time.time() - 10
        self.assertEqual(self.send(1, 2, total=1), 0)
        self.assertEqual(self.send(1, send=-6, created=-5, end=1), 0)
        self.assertEqual(self.send(1, 3, total=1), 1)

    def test_same_sender_two_batches_of_520_and_replay(self):
        self.fixed_clock()
        for group in [1, 2]:
            self.assertEqual(self.send(520, group=group), 520)
            self.assertEqual(self.send(520, group=group, end=1), 0)
        self.assertEqual(self.send(520, mid=1), 0)
        row = self.db.connection.execute(
            "SELECT SUM(quantity),COUNT(DISTINCT sender_key) FROM gifts"
        ).fetchone()
        self.assertEqual(tuple(row), (1040, 1))

    def test_recovery_transaction_and_later_pause(self):
        clock = self.fixed_clock()
        self.assertEqual(self.send(1, 2, total=1), 0)
        with patch.object(self.db, "_rollup_gift", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.send(1, send=-6, end=1, mid=22)
        self.assertEqual(self.db.connection.execute(
            "SELECT quantity FROM gift_counter_baselines"
        ).fetchone()[0], 2)
        self.assertEqual(self.send(1, send=-6, end=1, mid=22), 2)
        clock.return_value += 8
        resume = time.time() - 5
        self.assertEqual(self.send(1, 7, total=1, cutoff=resume), 0)
        self.assertEqual(self.send(1, 8, total=1, cutoff=resume), 1)
        self.assertEqual(self.db.gift_totals(self.key, "801")["quantity"], 3)

    def test_bulk(self):
        self.assertEqual(
            sum(self.send(group=g, user=100 + g) for g in range(1, 101)), 10000
        )
        self.assertEqual(
            sum(self.send(group=g, user=100 + g, end=1) for g in range(1, 101)), 0
        )
        self.assertEqual(
            tuple(
                self.db.connection.execute(
                    "SELECT SUM(quantity),COUNT(DISTINCT sender_key),SUM(quantity*unit_diamonds) FROM gifts"
                ).fetchone()
            ),
            (10000, 100, 90000),
        )
