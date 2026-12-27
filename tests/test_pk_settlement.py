"""Native team membership, sparse terminal batches and conservative outcomes."""
import copy
import unittest
from types import SimpleNamespace

import test_pk_monitor as baseline
from test_pk_monitor import NOW, ROOM
from live_monitor.pk_monitor import PKMonitor
from live_monitor.pk_protocol import (BattleStart, BattleFinish, BattleConfig, BattleSettings,
                                      BattleUser, BaseUser, BattleScore, BattleLive, RoomBattleControl,
                                      RoomBattleInfo, RoomBattlePlayer, RoomBattleScores, RoomBattleTeam, decode_pk)
from live_monitor.vendor.douyin_proto import Common


def room_battle_packet(*, at=NOW, battle=700, room=200, control=2, **fields):
    common = Common(room_id=room, create_time=int(at * 1000), msg_id=int(at * 1000))
    info = RoomBattleInfo(battle_id=battle, **fields)
    if control is not None:
        message = RoomBattleControl(common=common, message_type=control, info=info)
        method = 'WebcastLinkmicTeamfightMessage'
    else:
        message = RoomBattleScores(common=common, info=info)
        method = 'WebcastLinkmicTeamfightScoreMessage'
    return SimpleNamespace(method=method, payload=bytes(message), msg_id=common.msg_id)


class PKRoomBattleTests(unittest.TestCase):
    setUp = baseline.PKMonitorTests.setUp
    tearDown = baseline.PKMonitorTests.tearDown

    def take(self, at=NOW, **fields):
        frame = room_battle_packet(at=at, **fields)
        event = decode_pk(frame, ROOM, at)
        return bool(event and self.monitor.observe(self.streamer, ROOM, event, NOW - 2, at))

    def arena(self):
        return self.monitor.snapshot(self.streamer, '200', detail=True)['current']

    def lineup(self):
        return [RoomBattleTeam(team_id=7, owner_id=100, score=8_120_000),
                RoomBattleTeam(team_id=8, owner_id=400, score=9_004_681,
                               players=[RoomBattlePlayer(user_id=401, score=92), RoomBattlePlayer(user_id=402)])]

    def test_two_rooms_start_and_native_team_scores_do_not_fill_off_mic_personal_score(self):
        self.assertTrue(self.take(battle_type=2, status=2, start_time=int(NOW), duration=180, teams=self.lineup()))
        record = self.arena()
        self.assertEqual((record['battle_id'], record['state'], record['score_basis']), ('700', 'active', 'room_battle'))
        self.assertTrue(record['start_observed'])
        self.assertEqual(record['scheduled_end'], NOW + 180)
        self.assertIsNone(record['own_score'])
        players = {player['anchor_id']: player for player in record['players']}
        self.assertEqual(players['100']['score']['team_value'], '8120000')
        self.assertEqual(players['400']['score']['team_value'], '9004681')
        self.assertEqual(players['401']['score']['value'], '92')
        self.assertNotIn('value', players['402']['score'])

    def test_sparse_opponent_update_requires_matching_round_and_keeps_own_team(self):
        partial = [RoomBattleTeam(team_id=8, score=9_010_000)]
        self.assertFalse(self.take(at=NOW + 10, control=None, teams=partial))
        self.assertTrue(self.take(battle_type=2, status=2, start_time=int(NOW), duration=180, teams=self.lineup()))
        self.assertFalse(self.take(at=NOW + 10, battle=701, control=None, teams=partial))
        self.assertFalse(self.take(at=NOW + 10, control=None, teams=[RoomBattleTeam(team_id=9, score=44)]))
        self.assertTrue(self.take(at=NOW + 10, control=None, teams=partial))
        self.assertFalse(self.take(at=NOW + 9, control=None, teams=[RoomBattleTeam(team_id=8, score=40)]))
        record = self.arena()
        observed = {p['anchor_id']: p['score']['team_value'] for p in record['players']}
        self.assertEqual((observed['100'], observed['400']), ('8120000', '9010000'))
        self.assertEqual(record['battle_id'], '700')

    def test_finish_uses_native_winner_and_preserves_hidden_scores(self):
        self.take(battle_type=2, status=2, start_time=int(NOW), duration=180, teams=self.lineup())
        final = [RoomBattleTeam(team_id=7, score=1_500_000, score_fuzzy='100万+', is_score_fuzzy=True),
                 RoomBattleTeam(team_id=8, score_str='2750008')]
        self.assertTrue(self.take(at=NOW + 180, control=5, battle_type=2, status=4, winner_id=8, teams=final))
        record = self.arena()
        self.assertEqual((record['state'], record['result']), ('finished', 'loss'))
        self.assertIsNone(record['own_score'])
        players = {p['anchor_id']: p['score'] for p in record['players']}
        self.assertEqual((players['100']['team_value'], players['100']['team_display']), (None, '100万+'))
        self.assertEqual(players['400']['team_value'], '2750008')
        self.assertFalse(self.take(at=NOW + 181, control=None, teams=[RoomBattleTeam(team_id=8, score=999)]))
        # A fuzzy flag without a display string cannot reveal the raw integer.
        masked = [RoomBattleTeam(team_id=7, score_str='1500000', is_score_fuzzy=True)]
        event = decode_pk(room_battle_packet(at=NOW + 182, control=5, battle_type=2, teams=masked), ROOM, NOW + 182)
        self.assertEqual(event['room_battle_teams']['7'], {'value': None, 'display': None, 'exact': False})
        summary = self.monitor.storage.session_summary('100', '200')
        self.assertEqual((summary['losses'], summary['confirmed_scored_rounds']), (1, 0))

    def test_mid_round_score_and_late_start_keep_fresh_team_totals(self):
        self.assertTrue(self.take(at=NOW + 4, control=None, battle_type=2, status=2, teams=self.lineup()))
        self.assertFalse(self.arena()['start_observed'])
        teams = [RoomBattleTeam(team_id=7, owner_id=100, score=25), self.lineup()[1]]
        self.assertTrue(self.take(battle_type=2, start_time=int(NOW), duration=180, teams=teams))
        record = self.arena()
        self.assertTrue(record['start_observed'])
        self.assertEqual(record['platform_clock_at'], NOW + 4)
        self.assertEqual(record['players'][0]['score']['team_value'], '8120000')

    def test_explicit_finish_with_older_stage_and_partial_lineup_closes_verified_round(self):
        self.take(battle_type=2, status=2, start_time=int(NOW), duration=180, teams=self.lineup())
        self.assertTrue(self.take(at=NOW + 160, control=5, battle_type=2, status=2, winner_id=7))
        record = self.arena()
        self.assertEqual((record['state'], record['result'], record['finished_at']), ('finished', 'win', NOW + 160))
        self.assertIsNone(record['players'][0]['score'].get('team_value'))

    def test_preparation_in_room_games_bad_members_and_other_rooms_are_not_pk(self):
        for overrides in ({'room': 201}, {'status': 1}, {'control': 1}, {'battle_type': 1}, {'battle': 0},
                          {'teams': [RoomBattleTeam(team_id=7, owner_id=999), self.lineup()[1]]},
                          {'teams': [self.lineup()[0], RoomBattleTeam(team_id=8, owner_id=100)]}):
            with self.subTest(overrides=overrides):
                self.assertFalse(self.take(**({'battle_type': 2, 'status': 2, 'teams': self.lineup()} | overrides)))
        self.assertIsNone(self.arena())

    def test_score_only_payload_does_not_merge_with_classic_pk(self):
        classic = decode_pk(baseline.frame('start', battle=700), ROOM, NOW)
        self.assertTrue(self.monitor.observe(self.streamer, ROOM, classic, NOW - 2, NOW))
        self.assertFalse(self.take(at=NOW + 1, control=None, teams=[RoomBattleTeam(team_id=7, score=400)]))
        self.assertEqual(self.arena()['score_basis'], 'individual')


class PKSettlementTests(unittest.TestCase):
    setUp=baseline.PKMonitorTests.setUp
    tearDown=baseline.PKMonitorTests.tearDown
    observe=baseline.PKMonitorTests.observe
    def packet(self, kind, left=2, right=2, *, at=NOW, battle=300, missing_teams=False,
               scores=None, native=None, only=None, individual=False):
        ids=list(range(100,100+left+right))
        members={uid:BattleUser(user=BaseUser(user_id=uid,nickname=f'P{uid}'),
                               team_id=0 if missing_teams or individual else 7 if uid<100+left else 8,
                               pk_result=(native or {}).get(uid,0)) for uid in ids if only is None or uid in only}
        settings=BattleSettings(battle_id=battle,start_time_ms=int(NOW*1000),duration=300,
                                config=BattleConfig(team_mode=0 if individual else 1))
        common=Common(room_id=200,create_time=int(at*1000),msg_id=int(at*1000))
        if kind=='start':
            msg=BattleStart(common=common,settings=settings,users=members);method='WebcastLinkMicBattleMethod'
        else:
            msg=BattleFinish(common=common,settings=settings,users=members,scores=scores or [])
            method='WebcastLinkMicBattleFinishMethod'
        return decode_pk(SimpleNamespace(method=method,payload=bytes(msg),msg_id=common.msg_id),ROOM,at)

    def take(self,event):
        return self.monitor.observe(self.streamer,ROOM,event,NOW-2,event['at'])

    def current(self):
        return self.monitor.snapshot(self.streamer,'200',detail=True)['current']

    def test_contributions_require_known_round_and_only_change_that_round(self):
        rankings = {'100': [{'rank': 1, 'nickname': 'own viewer', 'score': '25'}],
                    '999': [{'rank': 1, 'nickname': 'foreign viewer', 'score': '30'}]}
        done = self.packet('finish', left=1, right=1, at=NOW + 300, native={100: 1, 101: 2},
                           scores=[BattleScore(user_id=100, score=300, rank=1)])
        self.take(dict(done, contribution_ranks=rankings))
        self.assertEqual(set(self.current()['contribution_ranks']), {'100'})
        self.assertNotIn('contribution_ranks', self.monitor.snapshot(self.streamer, '200')['current'])

        sparse = self.packet('finish', left=1, right=1, at=NOW + 301, only=[])
        opponent = {'101': [{'rank': 1, 'nickname': 'peer viewer', 'score': '17'}]}
        self.assertFalse(self.take(dict(sparse, battle_id='400', contribution_ranks=opponent)))
        self.assertTrue(self.take(dict(sparse, contribution_ranks=opponent)))
        duplicate = self.packet('finish', left=1, right=1, at=NOW + 302, only=[])
        self.assertFalse(self.take(dict(duplicate, contribution_ranks=opponent)))

        self.take(self.packet('start', left=1, right=1, battle=301, at=NOW + 310))
        late = self.packet('finish', left=1, right=1, at=NOW + 312, only=[])
        corrected = {'101': [{'rank': 1, 'nickname': 'peer viewer', 'score': '19'}]}
        self.assertTrue(self.take(dict(late, contribution_ranks=corrected)))
        older = self.packet('finish', left=1, right=1, at=NOW + 311, only=[])
        self.assertFalse(self.take(dict(older, contribution_ranks=opponent)))
        self.assertEqual(self.current()['battle_id'], '301')
        self.assertNotIn('contribution_ranks', self.current())

        restarted = PKMonitor(self.db)
        archived = restarted.storage.get('100', '200', '300')
        self.assertEqual((archived['own_score'], archived['result']), ('300', 'win'))
        self.assertEqual(archived['contribution_ranks']['100']['entries'], rankings['100'])
        self.assertEqual(archived['contribution_ranks']['101']['entries'], corrected['101'])

    def test_terminal_rank_prefix_cannot_replace_a_longer_confirmed_list(self):
        start = self.packet('finish', left=1, right=1, at=NOW + 300)
        ranks = [{'rank': rank, 'nickname': f'观众 {rank}', 'score': str(100 - rank)} for rank in range(1, 7)]
        self.assertTrue(self.take(dict(start, contribution_ranks={'100': ranks[:3]})))
        self.assertTrue(self.take(dict(start, event_id='rank-extension', contribution_ranks={'100': ranks})))
        repeated = dict(start, at=NOW + 301, event_id='later-prefix', contribution_ranks={'100': ranks[:3]})
        self.assertFalse(self.take(repeated))
        self.assertEqual(self.monitor.storage.get('100', '200', '300')['contribution_ranks']['100']['entries'], ranks)

    def test_split_terminal_personal_score_confirmed_in_both_arrival_orders(self):
        own = BattleScore(user_id=100, score=1_638_657, relative_text='落后400740', rank=2,
                          new_score_open=True, score_version=42)
        peer = BattleScore(user_id=101, score=2_039_397, rank=1, score_version=42)
        for index, split in enumerate(((own, peer), (peer, own))):
            with self.subTest(first=split[0].user_id):
                at = NOW + 300 + index * 300
                battle = 300 + index
                self.take(self.packet('finish', left=1, right=1, individual=True, battle=battle, at=at, scores=[split[0]]))
                self.assertIsNone(self.current()['own_score'])
                self.take(self.packet('finish', left=1, right=1, individual=True, battle=battle, at=at + 1, scores=[split[1]]))
                record = self.monitor.storage.get('100', '200', str(battle))
                self.assertEqual((record['own_score'], record['result']), ('1638657', 'loss'))
                self.assertNotIn('finish_gap_candidates', record)
        summary = self.monitor.storage.session_summary('100', '200')
        self.assertEqual((summary['confirmed_scored_rounds'], summary['cumulative_score']), (2, '3277314'))

    def test_terminal_gap_needs_peer_exact_final_version_and_same_round(self):
        own = BattleScore(user_id=100, score=1_638_657, relative_text='落后400740', new_score_open=True, score_version=42)
        live = baseline.frame('score', at=NOW + 1, score=1_635_000)
        self.take(decode_pk(live, ROOM, NOW + 1))
        self.take(self.packet('finish', left=1, right=1, individual=True, at=NOW + 300, scores=[own]))
        saved = self.current()['players'][0]['score']
        self.assertEqual((saved['value'], saved['last_observed_value']), (None, '1635000'))
        wrong_versions = [BattleScore(user_id=101, score=2_039_397, rank=1, score_version=43),
                          BattleScore(user_id=101, rank=1, score_version=42)]
        for offset, other in enumerate(wrong_versions, 1):
            self.take(self.packet('finish', left=1, right=1, individual=True, at=NOW + 300 + offset, scores=[other]))
            self.assertIsNone(self.current()['own_score'])
        correct = BattleScore(user_id=101, score=2_039_397, rank=1, score_version=42)
        self.take(self.packet('finish', left=1, right=1, individual=True, battle=301, at=NOW + 303, scores=[correct]))
        self.assertIsNone(self.monitor.storage.get('100', '200', '300')['own_score'])
        self.take(self.packet('finish', left=1, right=1, individual=True, battle=300, at=NOW + 304, scores=[correct]))
        self.assertEqual(self.monitor.storage.get('100', '200', '300')['own_score'], '1638657')
        self.assertEqual(self.current()['battle_id'], '301')

    def test_conflicting_split_gap_integers_stay_unconfirmed(self):
        for offset, (raw, gap) in enumerate([(1_638_657, '落后400740'), (1_638_660, '落后400737')]):
            score = BattleScore(user_id=100, score=raw, relative_text=gap, new_score_open=True, score_version=42)
            self.take(self.packet('finish', left=1, right=1, individual=True, at=NOW + 300 + offset, scores=[score]))
        other = BattleScore(user_id=101, score=2_039_397, rank=1, score_version=42)
        self.take(self.packet('finish', left=1, right=1, individual=True, at=NOW + 302, scores=[other]))
        self.assertIsNone(self.current()['own_score'])

    def test_native_result_presence_and_unknown_enum_are_preserved(self):
        event=self.packet('finish',individual=True,native={100:1,101:2,102:3})
        self.assertEqual([p['pk_result'] for p in event['players']],[1,2,3,None])
        self.take(event);current=self.current()
        self.assertEqual(current['result'],'win')
        self.assertEqual([p['result'] for p in current['players']],['win','loss','unknown','unknown'])

    def test_2v2_3v3_4v4_and_asymmetric_one_rank_per_team(self):
        for n,(left,right) in enumerate([(2,2),(3,3),(4,4),(2,3),(1,4)]):
            with self.subTest(left=left,right=right):
                self.take(self.packet('start',left,right,battle=300+n,at=NOW+400*n))
                self.take(self.packet('finish',left,right,battle=300+n,at=NOW+400*n+300,
                    missing_teams=True,scores=[BattleScore(user_id=100,score=500,team_rank=1,team_score=1100),
                                             BattleScore(user_id=100+left,score=400,team_rank=2,team_score=900)]))
                current=self.current();self.assertEqual(current['result'],'win')
                self.assertEqual([p['result'] for p in current['players']],['win']*left+['loss']*right)
                self.assertEqual([p['team_id'] for p in current['players']],['7']*left+['8']*right)

    def test_sparse_final_batches_preserve_earlier_final_and_repair_statistics(self):
        self.take(self.packet('start'))
        self.take(self.packet('finish',at=NOW+300,only=[100,101],scores=[BattleScore(user_id=100,score=500,team_rank=1)]))
        self.assertEqual(self.current()['result'],'unknown')
        other=self.packet('finish',at=NOW+301,only=[102,103],missing_teams=True,
                          scores=[BattleScore(user_id=102,score=400,team_rank=2)])
        self.assertTrue(self.take(other))  # own identity is already verified in this round
        self.assertEqual(self.current()['result'],'win');self.assertEqual(self.current()['own_score'],'500')
        self.take(self.packet('finish',at=NOW+302,only=[100],missing_teams=True))
        self.assertEqual(self.current()['own_score'],'500');self.assertEqual(self.current()['result'],'win')
        restarted=PKMonitor(self.db).snapshot(self.streamer,'200',detail=True)
        self.assertEqual(restarted['summary']['wins'],1);self.assertEqual(restarted['summary']['win_rate'],1)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM pk_rounds').fetchone()[0],1)

    def test_live_scores_are_not_final_but_final_rank_only_keeps_final_score(self):
        self.observe('score',at=NOW+1,score=900)
        self.take(self.packet('finish',individual=True,left=1,right=1,at=NOW+300,scores=[BattleScore(user_id=100,rank=1),BattleScore(user_id=101,rank=2)]))
        self.assertIsNone(self.current()['own_score'])
        self.take(self.packet('finish',individual=True,left=1,right=1,at=NOW+301,scores=[BattleScore(user_id=100,score=500)]))
        self.take(self.packet('finish',individual=True,left=1,right=1,at=NOW+302,scores=[BattleScore(user_id=100,rank=1)]))
        self.assertEqual(self.current()['own_score'],'500')

    def test_later_rounded_labels_do_not_erase_exact_native_settlement(self):
        self.take(self.packet('start'))
        self.take(self.packet('finish',at=NOW+300,scores=[BattleScore(user_id=100,score=1859521,team_score=4605037,team_rank=1),
                                                        BattleScore(user_id=102,team_rank=2)]))
        later=self.packet('finish',at=NOW+301,only=[100],scores=[BattleScore(user_id=100,score=1000000,large=True,
                          blur='100万+',team_relative=True,team_text='领先100万+')])
        self.assertIsNone(later['scores'][0]['value'])
        self.assertIsNone(later['scores'][0]['team_value'])
        self.take(later)
        current=self.monitor.storage.get('100','200','300')
        score=current['players'][0]['score']
        self.assertEqual((current['own_score'],score['team_value'],score['exact'],current['result']),('1859521','4605037',True,'win'))
        self.assertEqual(self.monitor.storage.session_summary('100','200')['cumulative_score'],'1859521')

    def test_live_team_observation_time_changes_only_when_that_field_is_received(self):
        self.take(self.packet('start'))
        for offset in (1,2):
            frame=baseline.frame('score',at=NOW+offset)
            message=BattleLive().parse(frame.payload)
            if offset==1:
                message.scores[0].team_score=400
                message.scores[1].team_score=400
            else:message.scores[0].team_score=425
            frame.payload=bytes(message)
            self.take(decode_pk(frame,ROOM,NOW+offset))
        scores=[p['score'] for p in self.current()['players'][:2]]
        self.assertEqual([(s['team_observed_at'],s['team_value']) for s in scores],[(NOW+2,'425'),(NOW+1,'400')])

    def test_unseen_other_only_terminal_cannot_introduce_round(self):
        self.assertFalse(self.take(self.packet('finish',only=[102,103],at=NOW+300)))

    def test_conflicting_team_or_native_rank_result_stays_unknown(self):
        self.take(self.packet('start'))
        event=self.packet('finish',at=NOW+300,scores=[BattleScore(user_id=100,team_rank=1),BattleScore(user_id=102,team_rank=2)],native={100:2})
        self.take(event);self.assertEqual(self.current()['result'],'unknown')
        event=self.packet('finish',at=NOW+301);event['players'][0]['team_id']='8'
        self.take(event);self.assertEqual(self.current()['players'][0]['team_id'],'7')
        self.assertTrue(self.current()['players'][0]['team_conflict']);self.assertEqual(self.current()['result'],'unknown')

    def test_contradictory_final_ranks_never_retain_a_win(self):
        self.take(self.packet('start'))
        self.take(self.packet('finish',at=NOW+300,scores=[BattleScore(user_id=100,team_rank=1),BattleScore(user_id=102,team_rank=2)]))
        self.assertEqual(self.current()['result'],'win')
        self.take(self.packet('finish',at=NOW+301,only=[101],scores=[BattleScore(user_id=101,team_rank=2)]))
        self.assertEqual(self.current()['result'],'unknown')

    def test_individual_multiplayer_placement_is_visible_without_binary_guess(self):
        self.take(self.packet('finish',individual=True,at=NOW+300,scores=[BattleScore(user_id=100,rank=3),BattleScore(user_id=101,rank=1)]))
        self.assertEqual(self.current()['result'],'unknown')
        self.assertEqual(self.current()['players'][0]['score']['rank'],3)
        self.take(self.packet('finish',individual=True,at=NOW+301,native={100:2}))
        self.assertEqual(self.current()['result'],'loss')

    def test_two_sided_draw_requires_equal_exact_finals(self):
        self.take(self.packet('finish',left=1,right=1,individual=True,at=NOW+300,
            scores=[BattleScore(user_id=100,rank=1,score=123),BattleScore(user_id=101,rank=1,score=123)]))
        self.assertEqual(self.current()['result'],'draw')

    def test_unknown_native_enum_is_not_overruled_by_inferred_ranks(self):
        self.take(self.packet('finish',left=1,right=1,individual=True,at=NOW+300,native={100:3},
            scores=[BattleScore(user_id=100,rank=1),BattleScore(user_id=101,rank=2)]))
        self.assertEqual(self.current()['result'],'unknown')

    def test_unchanged_terminal_replay_id_does_not_rewrite_storage(self):
        event=self.packet('finish',at=NOW+300,native={100:1,102:2})
        self.assertTrue(self.take(event))
        before=self.current()['updated_at'];event['event_id']='different-id';event['at']+=1
        self.assertFalse(self.take(event));self.assertEqual(self.current()['updated_at'],before)

    def test_delayed_old_round_correction_keeps_current_round(self):
        self.take(self.packet('start'))
        self.take(self.packet('finish',at=NOW+300,scores=[BattleScore(user_id=100,score=500,team_rank=1)]))
        self.observe('start',at=NOW+400,battle=301)
        self.take(self.packet('finish',at=NOW+301,only=[102],scores=[BattleScore(user_id=102,team_rank=2)]))
        self.assertEqual(self.current()['battle_id'],'301')
        self.assertEqual(self.monitor.storage.get('100','200','300')['result'],'win')

    def test_existing_history_repairs_only_sufficient_evidence(self):
        self.take(self.packet('start'))
        self.take(self.packet('finish',at=NOW+300,scores=[BattleScore(user_id=100,team_rank=1),BattleScore(user_id=102,team_rank=2)]))
        record=copy.deepcopy(self.current());record['result']='unknown'
        self.monitor.storage.save(record)
        self.assertEqual(self.monitor.storage.history()['items'][0]['result'],'win')
        self.assertEqual(self.monitor.storage.session_summary('100','200')['wins'],1)
        record['battle_id']='299';record['players'][0]['score'].pop('team_rank')
        self.monitor.storage.save(record)
        self.assertEqual(self.monitor.storage.get('100','200','299')['result'],'unknown')


if __name__=='__main__':unittest.main()
