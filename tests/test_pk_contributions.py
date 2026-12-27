import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from live_monitor.database import Database
from live_monitor.pk_contributions import (
    ARMIES_METHOD, AnchorArmy, ArmiesMessage, UserArmies, UserArmy,
)
from live_monitor.pk_monitor import PKMonitor
from live_monitor.pk_protocol import (
    BaseUser, BattleArmy, BattleFinish, BattleLive, BattleRankUser, BattleScore,
    BattleStart, BattleUser, LiveScore,
)
from live_monitor.vendor.douyin_proto import Common
from test_pk_monitor import NOW, ROOM, frame


def armies(at, size=20, *, side=101, room=200, other_size=7):
    def roster(anchor, count):
        users = [
            UserArmy(user_id=900 + i, nickname=f'user{i}', score=100 - i // 2)
            for i in range(count)
        ]
        return AnchorArmy(anchor_id=anchor, members=UserArmies(users=users))

    return ArmiesMessage(
        common=Common(room_id=room, msg_id=int(at * 1000), create_time=int(at * 1000)),
        sides=[roster(100, size), roster(side, other_size)],
    )


def multiplayer(kind, count, at, *, battle=300, teams=True, podium=False):
    event = frame(kind, battle, at)
    msg = {'start': BattleStart, 'score': BattleLive, 'finish': BattleFinish}[kind]().parse(event.payload)
    if kind != 'score':
        msg.settings.config.team_mode = int(teams)
        msg.users = {
            uid: BattleUser(user=BaseUser(user_id=uid, nickname=str(uid)),
                            team_id=(1 if uid == 100 else 2) if teams else 0)
            for uid in range(100, 100 + count)
        }
    if kind != 'start':
        cls = LiveScore if kind == 'score' else BattleScore
        msg.scores = [cls(user_id=uid, score=uid + 500) for uid in range(100, 100 + count)]
    if podium:
        msg.army_payloads = [bytes(BattleArmy(anchor_id=uid, ranks=[
            BattleRankUser(user_id=900 + i, nickname=f'user{i}', score=100 - i // 2)
            for i in range(3)
        ])) for uid in range(100, 100 + count)]
    event.payload = bytes(msg)
    return event


def multi_board(at, sizes):
    msg = armies(at)
    msg.sides = [
        AnchorArmy(anchor_id=100+i, members=armies(at, n).sides[0].members)
        for i, n in enumerate(sizes)
    ][::-1]
    return msg


class ContributionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Database(self.directory.name)
        self.addCleanup(self.db.close)
        self.streamer = dict(ROOM, id='test', nickname='test', avatar='')
        self.monitor = PKMonitor(self.db)
        self.feed = object()

    def send(self, message, at, feed=None):
        if isinstance(message, ArmiesMessage):
            message = SimpleNamespace(method=ARMIES_METHOD, payload=bytes(message))
        with patch('live_monitor.pk_monitor.time.time', return_value=at):
            return self.monitor.consume(self.streamer, message, ROOM, NOW - 1, feed or self.feed)

    def detail(self):
        return self.monitor.snapshot(self.streamer, '200', detail=True)['current']

    def test_multiplayer_matches_by_anchor_not_team_or_wire_position(self):
        for count, teams in [(4, True), (7, True), (9, True), (4, False)]:
            with self.subTest(count=count, teams=teams):
                battle = 300 + len(self.monitor.storage.history()['items'])
                def send(kind, offset):
                    self.send(multiplayer(kind, count, NOW + offset, battle=battle,
                                          teams=teams, podium=kind == 'finish'), NOW + offset)
                send('start', 0)
                send('score', 17)
                sizes = [20, 0, *range(2, count)]
                self.send(multi_board(NOW + 19, sizes), NOW + 19)
                send('score', 21)
                live = self.detail()['observed_contribution_ranks']
                self.assertEqual({uid: len(b['entries']) for uid, b in live.items()},
                                 {str(100+i): n for i, n in enumerate(sizes) if n})
                send('finish', 23)
                self.monitor = PKMonitor(self.db)
                saved = self.monitor.storage.get('100', '200', str(battle))
                self.assertEqual(live, saved['observed_contribution_ranks'])
                self.assertEqual([len(b['entries']) for b in saved['contribution_ranks'].values()], [3]*count)
                self.assertEqual(saved['own_score'], '600')

    def test_multiplayer_rejects_incomplete_duplicate_wrong_or_changed_roster(self):
        self.send(multiplayer('start', 4, NOW), NOW)
        for key in (101, 999):
            message = multi_board(NOW + 1, [9, 2, 3, 4])
            message.sides[0].anchor_id = key
            self.send(message, NOW + 1)
        self.send(multi_board(NOW + 1, [9, 2]), NOW + 1)
        self.send(multiplayer('score', 4, NOW + 2), NOW + 2)
        self.assertNotIn('observed_contribution_ranks', self.detail())
        self.send(multi_board(NOW + 3, [9, 2, 3, 4]), NOW + 3)
        self.send(multiplayer('score', 5, NOW + 4), NOW + 4)
        self.assertNotIn('observed_contribution_ranks', self.detail())

    def test_partial_feed_preview_is_private_and_needs_native_finish_for_history(self):
        for offset in [1, 18]:
            self.send(multiplayer('score', 4, NOW + offset), NOW + offset)
        self.send(multi_board(NOW + 19, [9, 10, 4, 0]), NOW + 19)
        self.send(multiplayer('score', 4, NOW + 21), NOW + 21)
        preview = self.detail()['segment_contribution_ranks']
        self.assertEqual(len(preview['100']['entries']), 9)
        self.assertNotIn('observed_contribution_ranks', self.detail())
        self.assertNotIn('segment_contribution_ranks', self.monitor.snapshot(self.streamer, '200')['current'])
        self.monitor.flush(NOW + 40)
        self.assertNotIn('segment_contribution_ranks', self.monitor.storage.get('100', '200', '300'))
        finish = multiplayer('finish', 4, NOW + 26, podium=True)
        msg = BattleFinish().parse(finish.payload)
        changed = BattleArmy().parse(msg.army_payloads[1])
        changed.ranks[0].score = 777
        msg.army_payloads[1] = bytes(changed)
        finish.payload = bytes(msg)
        self.send(finish, NOW + 26)
        saved = self.detail()
        self.assertFalse(saved['start_observed'])
        self.assertNotIn('segment_contribution_ranks', saved)
        self.assertEqual(set(saved['observed_contribution_ranks']), {'100', '102'})
        self.assertEqual(saved['contribution_ranks']['101']['entries'][0]['score'], '777')

    def test_preview_never_crosses_feed_or_survives_unverified_finish(self):
        for offset in [1, 17]:
            self.send(multiplayer('score', 4, NOW + offset), NOW + offset)
        self.send(multi_board(NOW + 19, [20]*4), NOW + 19)
        self.send(multiplayer('score', 4, NOW + 20), NOW + 20)
        self.assertIn('segment_contribution_ranks', self.detail())
        other = object()
        self.send(multiplayer('score', 4, NOW + 22), NOW + 22, feed=other)
        self.assertNotIn('segment_contribution_ranks', self.detail())
        self.send(multiplayer('finish', 4, NOW + 23, podium=True), NOW + 23, feed=other)
        self.assertNotIn('observed_contribution_ranks', self.detail())

    def test_observed_and_terminal_are_distinct_and_only_in_detail(self):
        self.send(frame(), NOW)
        changes = self.monitor.changed_revision
        self.assertFalse(self.send(armies(NOW + 1), NOW + 1))
        self.assertEqual(changes, self.monitor.changed_revision)
        self.assertNotIn('observed_contribution_ranks', self.detail())
        self.send(frame('score', at=NOW + 2), NOW + 2)
        observed = self.detail()['observed_contribution_ranks']
        self.assertEqual([len(observed[key]['entries']) for key in ('100', '101')], [20, 7])
        self.assertEqual(observed['100']['entries'][1], {'rank': 2, 'nickname': 'user1', 'score': '100'})
        self.assertNotIn('observed_contribution_ranks', self.monitor.snapshot(self.streamer, '200')['current'])
        self.assertNotIn('observed_contribution_ranks', self.monitor.storage.get('100', '200', '300'))
        self.send(armies(NOW + 3), NOW + 3)
        terminal = frame('finish', at=NOW + 7)
        payload = BattleFinish().parse(terminal.payload)
        payload.army_payloads = [bytes(BattleArmy(anchor_id=100, ranks=[
            BattleRankUser(user_id=900 + i, nickname=f'user{i}', score=200 - i) for i in range(3)
        ]))]
        terminal.payload = bytes(payload)
        self.send(terminal, NOW + 7)
        self.monitor = PKMonitor(self.db)
        saved = self.detail()
        self.assertEqual(saved['observed_contribution_ranks']['100']['at'], NOW + 3)
        self.assertEqual(saved['observed_contribution_ranks']['100']['entries'], observed['100']['entries'])
        self.assertEqual(len(saved['contribution_ranks']['100']['entries']), 3)
        self.assertEqual(saved['contribution_ranks']['100']['entries'][0]['score'], '200')
        item, = self.monitor.storage.history()['items']
        for key in ('observed_contribution_ranks', 'contribution_ranks'):
            self.assertNotIn(key, item)
            self.assertTrue(item['has_' + key])

    def test_empty_side_preserves_last_verified_list_and_its_time(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1, 2, other_size=15), NOW + 1)
        self.send(frame('score', at=NOW + 2), NOW + 2)
        self.send(armies(NOW + 3, 6, other_size=0), NOW + 3)
        self.send(frame('score', at=NOW + 4), NOW + 4)
        ranks = self.detail()['observed_contribution_ranks']
        self.assertEqual([len(ranks[uid]['entries']) for uid in ('100','101')], [6,15])
        self.assertEqual(ranks['101']['at'], NOW + 1)
        self.send(armies(NOW + 5, 0, other_size=3), NOW + 5)
        self.send(frame('finish', at=NOW + 6), NOW + 6)
        saved = self.monitor.storage.get('100', '200', '300')['observed_contribution_ranks']
        self.assertEqual([len(saved[uid]['entries']) for uid in ('100','101')], [6,3])
        self.assertEqual(saved['100']['at'], NOW + 3)

    def test_continuous_one_sided_updates_do_not_starve_the_other_side(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1, 7, other_size=12), NOW+1)
        for i in range(2,14):
            packet = armies(NOW + i, i, other_size=0)
            packet.sides[0].members.users[0].score = 100+i
            self.send(packet, NOW+i)
            if not i%3:
                self.send(frame('score', at=NOW + i), NOW+i)
                ranks=self.detail()['observed_contribution_ranks']
                self.assertEqual(ranks['101']['at'], NOW+1)
                self.assertEqual(ranks['100']['at'], NOW+i-1)
        self.send(frame('finish', at=NOW + 14),NOW+14)
        saved=self.monitor.storage.get('100','200','300')
        self.assertEqual(saved['observed_contribution_ranks']['100']['entries'][0]['score'],'113')
        self.assertEqual(len(saved['observed_contribution_ranks']['101']['entries']),12)
        self.assertNotIn('contribution_ranks',saved)

    def test_reordered_or_same_tick_board_waits_for_strict_later_boundary(self):
        self.send(frame(),NOW)
        self.send(frame('score',at=NOW+3),NOW+3)
        self.send(armies(NOW+2,4,other_size=0),NOW+3)
        self.send(armies(NOW+3,0,other_size=6),NOW+3)
        self.assertNotIn('observed_contribution_ranks',self.detail())
        self.send(frame('score',at=NOW+4),NOW+4)
        ranks=self.detail()['observed_contribution_ranks']
        self.assertEqual([ranks[k]['at'] for k in ('100','101')],[NOW+2,NOW+3])

    def test_delayed_board_survives_dense_numbered_scores(self):
        self.send(frame(), NOW)
        for step in range(1, 61):
            at = NOW + step / 10
            self.send(frame('score', at=at), at)
        self.send(armies(NOW + 1, 8), NOW + 6)
        self.send(frame('score', at=NOW + 7), NOW + 7)
        self.assertEqual(8, len(self.detail()['observed_contribution_ranks']['100']['entries']))

    def test_detail_separates_missing_and_pending_without_archiving_status(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1, 0, other_size=4), NOW + 1)
        self.assertEqual({'100': 'empty', '101': 'pending'}, self.detail()['process_rank_status'])
        self.assertNotIn('process_rank_status', self.monitor.snapshot(self.streamer, '200')['current'])
        self.send(frame('score', at=NOW + 17), NOW + 17)
        self.assertEqual('timing', self.detail()['process_rank_status']['101'])
        self.assertNotIn('observed_contribution_ranks', self.detail())
        self.send(frame('finish', at=NOW + 18), NOW + 18)
        self.assertNotIn('process_rank_status', self.detail())
        self.assertNotIn('process_rank_status', self.monitor.storage.get('100', '200', '300'))

    def test_repeat_start_of_same_round_does_not_drop_pending_board(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1, 8), NOW + 1)
        self.send(frame('start', at=NOW + 2), NOW + 2)
        self.send(frame('score', at=NOW + 3), NOW + 3)
        self.assertEqual(8, len(self.detail()['observed_contribution_ranks']['100']['entries']))

    def test_independent_pending_sides_with_empty_and_invalid_updates(self):
        self.send(multiplayer('start',4,NOW),NOW)
        self.send(multi_board(NOW+1,[6,0,3,2]),NOW+1)
        next_msg=multi_board(NOW+2,[0,5,7,0])
        next_msg.sides[1].members.users[0].score=-1
        self.send(next_msg,NOW+2)
        self.send(multiplayer('score',4,NOW+3),NOW+3)
        live=self.detail()['observed_contribution_ranks']
        self.assertEqual([len(live[str(i)]['entries']) for i in range(100,104)],[6,5,3,2])
        self.assertEqual(live['102']['at'],NOW+1)

    def test_newest_whole_snapshot_only_not_largest_or_union(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1), NOW + 1)
        self.send(frame('score', at=NOW + 2), NOW + 2)
        self.send(armies(NOW + 4, 5, other_size=0), NOW + 4)
        self.send(armies(NOW + 3, 15), NOW + 5)
        self.send(frame('finish', at=NOW + 6), NOW + 6)
        saved = self.detail()
        self.assertNotIn('contribution_ranks', saved)
        observed = saved['observed_contribution_ranks']
        # The reordered +3 update is still the latest valid opponent reading.
        self.assertEqual(set(observed), {'100', '101'})
        self.assertEqual(observed['101']['at'], NOW + 3)
        self.assertEqual(len(observed['101']['entries']), 7)
        self.assertEqual(len(observed['100']['entries']), 5)
        self.assertEqual(observed['100']['at'], NOW + 4)

    def test_repeated_platform_identifier_cannot_freeze_either_board(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1, 4, other_size=1), NOW + 1)
        self.send(frame('score', at=NOW + 2), NOW + 2)
        live = armies(NOW + 3, 20, other_size=20)
        for i in (6, 9):
            live.sides[1].members.users[i].user_id = live.sides[1].members.users[1].user_id
        self.send(live, NOW + 3)
        self.send(frame('finish', at=NOW + 4), NOW + 4)
        saved = self.monitor.storage.get('100', '200', '300')
        self.assertNotIn('contribution_ranks', saved)
        ranks = saved['observed_contribution_ranks']
        self.assertEqual([len(ranks[key]['entries']) for key in ('100', '101')], [20, 20])
        self.assertEqual([e['rank'] for e in ranks['101']['entries'] if e.get('identity_unconfirmed')], [2, 7, 10])
        self.assertFalse(any('user_id' in e or e.get('identity_unconfirmed') for e in ranks['100']['entries']))
        self.assertEqual(saved['own_score'], '25311895')

    def test_malformed_side_does_not_clear_old_timestamp_or_block_valid_opponent(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1), NOW + 1)
        self.send(frame('score', at=NOW + 2), NOW + 2)
        inverted = armies(NOW + 3, 8)
        inverted.sides[1].members.users[2].score = 999
        self.send(inverted, NOW + 3)
        self.send(frame('score', at=NOW + 4), NOW + 4)
        ranks = self.detail()['observed_contribution_ranks']
        self.assertEqual((len(ranks['100']['entries']), ranks['100']['at']), (8, NOW + 3))
        self.assertEqual(ranks['101']['at'], NOW + 1)
        missing = armies(NOW + 5, 11)
        missing.sides[1].members.users[0] = UserArmy(user_id=900, nickname='unknown')
        self.send(missing, NOW + 5)
        self.send(frame('finish', at=NOW + 6), NOW + 6)
        ranks = self.detail()['observed_contribution_ranks']
        self.assertEqual((len(ranks['100']['entries']), ranks['100']['at']), (11, NOW + 5))
        self.assertEqual(ranks['101']['at'], NOW + 1)

    def test_ambiguous_missing_or_malformed_snapshot_never_changes_result(self):
        self.send(frame(), NOW)
        v2 = armies(NOW + 1)
        v2.rank_list_v2 = b'separate unverified format'
        for message in (
            v2, armies(NOW + 1, side=100), armies(NOW + 1, side=102),
            armies(NOW + 1, room=201), armies(NOW - 2), armies(NOW + 301),
        ):
            self.send(message, NOW + 1)
        self.send(armies(NOW + 1), NOW + 1, feed=object())
        self.send(frame('finish', at=NOW + 2), NOW + 2)
        self.assertNotIn('observed_contribution_ranks', self.detail())
        self.assertEqual(self.detail()['own_score'], '25311895')
        self.assertEqual(self.monitor.parse_errors + self.monitor.storage_errors, 0)

    def test_stage_needs_same_feed_explicit_start_and_bounded_enclosure(self):
        for case in ['switch', 'restart', 'no_start', 'timeout', 'team', 'interrupt', 'same_timestamp']:
            with self.subTest(case=case):
                battle = 400 + len(self.monitor.storage.history()['items'])
                first = frame('score' if case == 'no_start' else 'start', battle)
                if case == 'team':
                    payload = BattleStart().parse(first.payload)
                    payload.users[100].team_id = 10
                    first.payload = bytes(payload)
                self.send(first, NOW)
                self.send(armies(NOW + 1), NOW + 1)
                if case == 'restart':
                    self.monitor = PKMonitor(self.db)
                elif case == 'interrupt':
                    self.monitor.interrupt()
                end = NOW + {'timeout': 22, 'same_timestamp': 1}.get(case, 3)
                self.send(frame('finish', battle, end), end, feed=object() if case == 'switch' else self.feed)
                self.assertEqual(self.detail()['battle_id'], str(battle))
                self.assertNotIn('observed_contribution_ranks', self.detail())

    def test_immediate_rematch_ignores_ambiguous_previous_board(self):
        self.send(frame(), NOW)
        self.send(frame('finish', at=NOW + 2), NOW + 2)
        self.send(frame('start', 301, NOW + 3), NOW + 3)
        self.send(armies(NOW + 4), NOW + 4)
        self.send(frame('score', 301, NOW + 6), NOW + 6)
        self.assertNotIn('observed_contribution_ranks', self.detail())
        self.send(armies(NOW + 17, 4), NOW + 17)
        self.send(frame('score', 301, NOW + 19), NOW + 19)
        self.assertEqual(len(self.detail()['observed_contribution_ranks']['100']['entries']), 4)

    def test_delayed_previous_finish_cannot_attribute_pending_snapshot_to_next_round(self):
        self.send(frame(), NOW)
        self.send(armies(NOW + 1), NOW + 1)
        second = frame('start', 301, NOW + 4)
        start = BattleStart().parse(second.payload)
        start.settings.start_time_ms = int((NOW + 4) * 1000)
        second.payload = bytes(start)
        self.send(second, NOW + 4)
        self.send(armies(NOW + 2), NOW + 5)
        self.send(frame('finish', at=NOW + 3), NOW + 6)
        self.send(frame('score', 301, NOW + 7), NOW + 7)
        self.assertEqual(self.detail()['battle_id'], '301')
        self.assertNotIn('observed_contribution_ranks', self.detail())
        self.assertNotIn('observed_contribution_ranks', self.monitor.storage.get('100', '200', '300'))
