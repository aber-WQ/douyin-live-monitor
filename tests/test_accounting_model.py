"""Independent maxima and operation sequences; no platform/browser needed."""

import tempfile
import time
import unittest

from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from live_monitor.database import Database
from live_monitor.vendor.douyin_proto import Common, GiftMessage, GiftStruct, User


def room():
    return dict(
        web_rid="100001",
        anchor_id="900",
        nickname="合成模型",
        url="https://live.douyin.com/100001",
    )


def message(count, mid, group, recipient=900):
    return GiftMessage(
        common=Common(room_id=800, msg_id=mid, create_time=int(time.time())),
        gift_id=7,
        gift=GiftStruct(id=7, name="合成模型礼物", diamond_count=99, type=2),
        user=User(id=42),
        to_user=User(id=recipient),
        group_id=group,
        repeat_count=count,
    )


class CumulativeModelTests(unittest.TestCase):
    @settings(max_examples=100, deadline=None, derandomize=True, database=None)
    @given(
        st.lists(
            st.tuples(st.integers(1, 6), st.integers(1, 500)), min_size=1, max_size=50
        )
    )
    def test_independent_maxima_match_detail_daily_and_reports(self, events):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(directory)
            try:
                identifier = db.add_streamer(room())
                model = {}
                for mid, (group, count) in enumerate(events, 1):
                    model[group] = max(model.get(group, 0), count)
                    db.gift(
                        identifier, "800", message(count, mid, group), mid, 0, "900"
                    )
                expected = sum(model.values())
                for totals in [
                    db.gift_totals(identifier, "800"),
                    db.today_totals(identifier),
                    db.today_gift_views([identifier])[identifier]["today_gifts"],
                    db.today_detail(identifier)["gift_totals"],
                    db.reports()["rows"][0],
                ]:
                    self.assertEqual(
                        (totals["quantity"], totals["known_diamonds"]),
                        (expected, expected * 99),
                    )
                for mid, (group, count) in reversed(list(enumerate(events, 1))):
                    self.assertEqual(
                        db.gift(
                            identifier, "800", message(count, mid, group), mid, 0, "900"
                        ),
                        0,
                    )
                self.assertEqual(
                    db.gift_totals(identifier, "800")["quantity"], expected
                )
            finally:
                db.close()


class AccountingStateModel(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.identifier = self.db.add_streamer(room())
        self.scope = "anchor"
        self.removed = False
        self.events = {}
        self.mid = 0

    @rule(
        group=st.integers(1, 5),
        count=st.integers(1, 100),
        recipient=st.sampled_from([900, 901]),
    )
    def progress(self, group, count, recipient):
        if self.removed:
            return
        self.mid += 1
        key = (group, recipient)
        if self.scope == "room" or recipient == 900:
            self.events[key] = max(self.events.get(key, 0), count)
        self.db.gift(
            self.identifier,
            "800",
            message(count, self.mid, group, recipient),
            self.mid,
            0,
            "900",
            self.scope,
        )

    @rule(scope=st.sampled_from(["anchor", "room"]))
    def change_scope(self, scope):
        if not self.removed:
            self.scope = scope
            self.db.set_gift_scope(self.identifier, scope)

    @rule()
    def remove(self):
        self.db.remove_streamer(self.identifier)
        self.removed = True

    @rule()
    def readd(self):
        assert self.db.add_streamer(room()) == self.identifier
        self.removed = False

    @rule()
    def restart(self):
        self.db.close()
        self.db = Database(self.temp.name)

    @invariant()
    def consistent_totals(self):
        expected = sum(
            n
            for (_, recipient), n in self.events.items()
            if self.scope == "room" or recipient == 900
        )
        for r in [
            self.db.gift_totals(self.identifier, "800"),
            self.db.today_totals(self.identifier),
            self.db.today_gift_views([self.identifier])[self.identifier]["today_gifts"],
            self.db.today_detail(self.identifier)["gift_totals"],
            self.db.reports()["rows"][0],
        ]:
            assert (r["quantity"], r["known_diamonds"]) == (expected, expected * 99)
        assert self.db.gift_totals(self.identifier, "800")["senders"] == (
            1 if expected else 0
        )

    def teardown(self):
        self.db.close()
        self.temp.cleanup()


TestAccountingStateModel = AccountingStateModel.TestCase
TestAccountingStateModel.settings = settings(
    max_examples=50,
    stateful_step_count=35,
    deadline=None,
    derandomize=True,
    database=None,
)
