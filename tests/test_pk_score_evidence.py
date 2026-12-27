"""Personal score evidence is independent of placement and contribution counts."""

import unittest

import test_pk_monitor as base
from live_monitor.pk_protocol import (
    BattleFinish,
    BattleLive,
    BattleScore,
    LiveScore,
    decode_pk,
)
from test_pk_monitor import NOW, ROOM, frame


class PKScoreEvidenceTests(unittest.TestCase):
    setUp = base.PKMonitorTests.setUp
    tearDown = base.PKMonitorTests.tearDown

    def packet(self, kind, at, *scores):
        wire = frame(kind, at=at)
        packet = (BattleFinish if kind == "finish" else BattleLive)().parse(
            wire.payload
        )
        packet.scores = list(scores)
        wire.payload = bytes(packet)
        return decode_pk(wire, ROOM, at)

    def take(self, event):
        return self.monitor.observe(self.streamer, ROOM, event, NOW - 1, event["at"])

    def saved(self):
        return self.monitor.storage.get("100", "200", "300")

    def test_open_integer_with_padding_survives_both_methods(self):
        for kind, cls in [("score", LiveScore), ("finish", BattleScore)]:
            for field in ["blur", "relative_text"]:
                with self.subTest(kind=kind, field=field):
                    events = self.packet(
                        kind,
                        NOW + 10,
                        cls(
                            user_id=100,
                            score=3_667_604,
                            new_score_open=True,
                            score_version=55,
                            relative_text="落后400740",
                        ),
                        cls(
                            user_id=101,
                            score=4_068_344,
                            new_score_open=True,
                            score_version=55,
                            **{field: " "},
                        ),
                    )
                    self.assertEqual(
                        [s["value"] for s in events["scores"]], ["3667604", "4068344"]
                    )

    def test_padding_never_suppresses_a_real_label_or_confirms_a_sentinel(self):
        for override in [
            {"score": None},
            {"score": 1_000_000},
            {"score_version": None},
            {"new_score_open": False},
            {"relative_text": "落后约100万"},
            {"relative_text": "领先399999"},
            {"score": -5},
        ]:
            params = (
                dict(score=4_068_344, blur=" ", new_score_open=True, score_version=55)
                | override
            )
            peer = BattleScore(
                user_id=101, **{k: v for k, v in params.items() if v is not None}
            )
            event = self.packet("finish", NOW, peer)
            self.assertIsNone(event["scores"][0]["value"], override)

    def test_same_envelope_can_supply_two_distinct_finish_parts(self):
        own = BattleScore(user_id=100, rank=2, score=3_667_604, score_version=55)
        rival = BattleScore(user_id=101, rank=1, score=4_068_344, score_version=55)
        first = self.packet("finish", NOW + 300, own)
        second = self.packet("finish", NOW + 300, rival)
        self.assertTrue(self.take(first))
        self.assertTrue(self.take(second))
        self.assertFalse(self.take(second))
        self.assertFalse(self.take(first))
        r = self.saved()
        self.assertEqual((r["own_score"], r["result"]), ("3667604", "loss"))
        self.assertEqual(r["players"][1]["score"]["value"], "4068344")
        self.assertEqual(
            self.monitor.storage.session_summary("100", "200")["rounds"], 1
        )

    def test_mask_after_real_reading_keeps_observation_only_until_exact_finish(self):
        self.take(
            self.packet(
                "score",
                NOW + 1,
                LiveScore(user_id=100, score=100),
                LiveScore(user_id=101, score=4_002_300, score_version=47),
            )
        )
        self.take(
            self.packet(
                "score",
                NOW + 2,
                LiveScore(user_id=100, score=123),
                LiveScore(user_id=101, score_version=49, blur="100万+", large=True),
            )
        )
        self.take(
            self.packet(
                "finish",
                NOW + 300,
                BattleScore(user_id=100, rank=2, score=3_667_604),
                BattleScore(user_id=101, rank=1, blur=" ", score_version=55),
            )
        )
        rival = self.saved()["players"][1]["score"]
        self.assertIsNone(rival["value"])
        self.assertEqual(rival["last_observed_value"], "4002300")
        self.assertEqual(rival["last_observed_at"], NOW + 1)
        self.assertFalse(rival["exact"])
        self.assertEqual(self.saved()["own_score"], "3667604")
        self.take(
            self.packet(
                "finish",
                NOW + 301,
                BattleScore(user_id=101, score=4_068_344, score_version=55),
            )
        )
        self.assertEqual(self.saved()["players"][1]["score"]["value"], "4068344")

    def test_no_final_inferred_from_prior_reading_or_other_player(self):
        self.take(
            self.packet("score", NOW + 1, LiveScore(user_id=100, score=3_667_604))
        )
        self.take(
            self.packet("score", NOW + 2, LiveScore(user_id=100, blur="落后100万+"))
        )
        self.take(
            self.packet("finish", NOW + 300, BattleScore(user_id=101, score=5_555_555))
        )
        record = self.saved()
        self.assertIsNone(record["own_score"])
        self.assertEqual(
            record["players"][0]["score"]["last_observed_value"], "3667604"
        )
        self.assertEqual(
            self.monitor.storage.session_summary("100", "200")[
                "confirmed_scored_rounds"
            ],
            0,
        )
