import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from live_monitor.database import Database
from live_monitor.pk_monitor import PKMonitor
from live_monitor.pk_protocol import (BattleArmy, BattleFinish, BattleLive, BattleRankUser, BattleScore,
                                     BattleSettings, BattleStart, BattleUser, BaseUser, LiveScore, decode_pk)
from live_monitor.vendor.douyin_proto import Common


NOW=1796027000.
ROOM={'room_id':'200','anchor_id':'100'}


def users():
    return {i:BattleUser(user=BaseUser(user_id=i,nickname=str(i))) for i in [100,101]}


def frame(kind='start',battle=300,at=NOW,score=25311895,hidden=False):
    common=Common(room_id=200,create_time=int(at*1000),msg_id=int(at*1000))
    settings=BattleSettings(battle_id=battle,start_time_ms=int(NOW*1000),duration=300,finished=1 if kind=='finish' else 0)
    if kind=='start':message=BattleStart(common=common,settings=settings,users=users());method='WebcastLinkMicBattleMethod'
    elif kind=='finish':
        message=BattleFinish(common=common,settings=settings,users=users(),scores=[BattleScore(user_id=100,score=score,rank=1,large=hidden,blur='100万+' if hidden else ''),BattleScore(user_id=101,score=20,rank=2)])
        method='WebcastLinkMicBattleFinishMethod'
    else:
        message=BattleLive(common=common,battle_id=battle,start_time_ms=int(NOW*1000),duration=300,scores=[LiveScore(user_id=100,score=score),LiveScore(user_id=101,score=20)])
        method='WebcastLinkMicMethod'
    return SimpleNamespace(method=method,payload=bytes(message),msg_id=common.msg_id)


class PKProtocolTests(unittest.TestCase):
    def test_settlement_contributions_follow_native_order_without_viewer_ids(self):
        event = frame('finish')
        message = BattleFinish().parse(event.payload)
        message.army_payloads = [
            bytes(BattleArmy(anchor_id=100, anchor_id_str='100', ranks=[
                BattleRankUser(user_id=901, nickname='alpha', score=9_007_199_254_740_993),
                BattleRankUser(user_id=902, nickname='beta'),
            ])),
            bytes(BattleArmy(anchor_id=101, ranks=[BattleRankUser(user_id_str='901', nickname='alpha', score=20)])),
        ]
        event.payload = bytes(message)
        rankings = decode_pk(event, ROOM, NOW)['contribution_ranks']
        self.assertEqual(rankings, {
            '100': [{'rank': 1, 'nickname': 'alpha', 'score': '9007199254740993'},
                    {'rank': 2, 'nickname': 'beta', 'score': None}],
            '101': [{'rank': 1, 'nickname': 'alpha', 'score': '20'}],
        })
        self.assertIsNone(decode_pk(event, {'room_id': '201', 'anchor_id': '100'}, NOW))

    def test_invalid_optional_contributions_leave_pk_settlement_intact(self):
        event = frame('finish')
        message = BattleFinish().parse(event.payload)
        message.army_payloads = [
            b'\xff',
            bytes(BattleArmy(anchor_id=100, anchor_id_str='101', ranks=[BattleRankUser(user_id=901, score=88)])),
            bytes(BattleArmy(anchor_id=101, ranks=[BattleRankUser(user_id=901, score=65)])),
            bytes(BattleArmy(anchor_id=101, ranks=[BattleRankUser(user_id=902, score=67)])),
        ]
        event.payload = bytes(message)
        decoded = decode_pk(event, ROOM, NOW)
        self.assertNotIn('contribution_ranks', decoded)
        self.assertEqual(decoded['scores'][0]['value'], '25311895')

    def test_native_contributions_can_contain_more_than_three_ranks(self):
        event = frame('finish')
        message = BattleFinish().parse(event.payload)
        message.army_payloads = [bytes(BattleArmy(anchor_id=100, ranks=[
            BattleRankUser(user_id=900 + rank, nickname=f'观众 {rank}', score=100 - rank)
            for rank in range(1, 7)
        ]))]
        event.payload = bytes(message)
        entries = decode_pk(event, ROOM, NOW)['contribution_ranks']['100']
        self.assertEqual([entry['rank'] for entry in entries], list(range(1, 7)))
        self.assertEqual(entries[-1], {'rank': 6, 'nickname': '观众 6', 'score': '94'})

    def test_native_time_ids_and_million_integer(self):
        e=decode_pk(frame('score'),ROOM,NOW);self.assertEqual(e['at'],NOW)
        self.assertEqual(e['battle_id'],'300');self.assertEqual(e['scores'][0]['value'],'25311895')
        self.assertEqual(e['scheduled_end'],NOW+300)
    def test_room_identity_and_missing_battle_or_score_are_not_zero(self):
        self.assertIsNone(decode_pk(frame(),{'room_id':'201','anchor_id':'100'},NOW))
        self.assertIsNone(decode_pk(frame(battle=0),ROOM,NOW))
        msg=BattleLive(common=Common(room_id=200,create_time=int(NOW)),battle_id=300,scores=[LiveScore(user_id=100)])
        event=SimpleNamespace(method='LinkMicMethod',payload=bytes(msg),msg_id=1)
        self.assertIsNone(decode_pk(event,ROOM,NOW)['scores'][0]['value'])
        # A wire-present zero differs from a missing proto3 scalar.
        msg.scores=[];event.payload=bytes(msg)+b'\x8a\x01\x04\x10\x64\x08\x00'
        self.assertEqual(decode_pk(event,ROOM,NOW)['scores'][0]['value'],'0')
    def test_blurred_score_and_non_pk_messages_are_never_exact(self):
        self.assertIsNone(decode_pk(frame('finish',hidden=True),ROOM,NOW)['scores'][0]['value'])
        event=frame();event.method='WebcastMatchAgainstScoreMessage'
        self.assertIsNone(decode_pk(event,ROOM,NOW))
        event.method='WebcastLinkMicArmiesMethod';self.assertIsNone(decode_pk(event,ROOM,NOW))
    def test_conflicting_user_ids_and_future_time_rejected(self):
        e=frame();m=BattleStart().parse(e.payload);m.users[100].user.user_id_str='101';e.payload=bytes(m)
        self.assertIsNone(decode_pk(e,ROOM,NOW))
        self.assertIsNone(decode_pk(frame(at=NOW+61),ROOM,NOW))
    def test_opened_native_decimal_is_exact_even_when_relative_flag_is_set(self):
        e=frame('finish');m=BattleFinish().parse(e.payload);m.settings.finished=0
        m.scores[0].relative=True;m.scores[0].new_score_open=True;m.scores[0].blur='25311895';e.payload=bytes(m)
        result=decode_pk(e,ROOM,NOW);self.assertEqual(result['scores'][0]['value'],'25311895');self.assertTrue(result['finished_explicit'])
        m.scores[0].blur='100万+';e.payload=bytes(m);self.assertIsNone(decode_pk(e,ROOM,NOW)['scores'][0]['value'])
        # No version/open confirmation above: retain the original protection.

    def test_real_opened_capped_display_preserves_native_integer_and_team_total(self):
        e=frame('score');m=BattleLive().parse(e.payload);score=m.scores[0]
        score.score=1859521;score.large=True;score.blur='100万+';score.relative_text='100万+'
        score.new_score_open=True;score.score_version=1235
        score.team_text='领先100万+';score.team_relative=True;score.team_score=4605037
        e.payload=bytes(m);decoded=decode_pk(e,ROOM,NOW)['scores'][0]
        self.assertEqual((decoded['value'],decoded['team_value']),('1859521','4605037'))
        self.assertTrue(decoded['exact'])
        for value,opened,version in [(1000000,True,1235),(1859521,False,1235),(1859521,True,0)]:
            score.score=value;score.new_score_open=opened
            if version:score.score_version=version
            else:score=LiveScore(user_id=100,score=value,large=True,blur='100万+',new_score_open=True);m.scores[0]=score
            e.payload=bytes(m);self.assertIsNone(decode_pk(e,ROOM,NOW)['scores'][0]['value'])

    def test_capped_directional_display_preserves_each_native_integer(self):
        for kind,message_type,score_type in [('score',BattleLive,LiveScore),('finish',BattleFinish,BattleScore)]:
            for display_field,label,own in [('relative_text','领先100万+',12_004_969),('blur','落后100万+',8_005_074)]:
                with self.subTest(kind=kind,display_field=display_field):
                    event=frame(kind)
                    message=message_type().parse(event.payload)
                    message.scores=[
                        score_type(user_id=100,score=own,new_score_open=True,score_version=42,**{display_field:label}),
                        score_type(user_id=101,score=10_083_126,blur='100万+',new_score_open=True,score_version=42),
                    ]
                    event.payload=bytes(message)
                    scores=decode_pk(event,ROOM,NOW)['scores']
                    self.assertEqual([s['value'] for s in scores],[str(own),'10083126'])
                    self.assertEqual(scores[0]['display'],label)

    def test_capped_gap_needs_open_versioned_integer_and_consistent_display(self):
        cases=[
            {'score':0}, {'score':1_000_000}, {'score_version':0}, {'new_score_open':False},
            {'blur':'落后100万+'}, {'relative_text':'领先约100万'},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                metadata={'score':12_004_969,'new_score_open':True,'score_version':42,'relative_text':'领先100万+'}
                event=frame('score')
                message=BattleLive().parse(event.payload)
                message.scores[0]=LiveScore(user_id=100,**(metadata|changes))
                event.payload=bytes(message)
                self.assertIsNone(decode_pk(event,ROOM,NOW)['scores'][0]['value'])

    def test_numeric_personal_gap_keeps_native_score_in_live_and_finish(self):
        for kind,message_type,score_type in [('score',BattleLive,LiveScore),('finish',BattleFinish,BattleScore)]:
            for field,label,own,other in [
                ('relative_text','领先400740',2_039_397,1_638_657),
                ('blur','落后400740',1_638_657,2_039_397),
            ]:
                with self.subTest(kind=kind,label=label):
                    event=frame(kind)
                    message=message_type().parse(event.payload)
                    message.scores=[
                        score_type(user_id=100,score=own,new_score_open=True,score_version=42,**{field:label}),
                        score_type(user_id=101,score=other,score_version=42),
                    ]
                    event.payload=bytes(message)
                    scores=decode_pk(event,ROOM,NOW)['scores']
                    self.assertEqual([s['value'] for s in scores],[str(own),str(other)])
                    self.assertEqual(scores[0]['display'],label)

    def test_numeric_personal_gap_cannot_replace_missing_or_conflicting_native_score(self):
        variants=[
            ({'score':0},{}),
            ({'score':400740},{}),
            ({'new_score_open':False},{}),
            ({'score_version':0},{}),
            ({},{'score_version':43}),
            ({},{'score':1_738_657}),
            ({},{'blur':'100万+'}),
            ({'blur':'落后400740'},{}),
            ({'relative_text':'领先约400740'},{}),
            ({'blur':'100万+'},{}),
        ]
        for own,other in variants:
            with self.subTest(own=own,other=other):
                event=frame('finish')
                message=BattleFinish().parse(event.payload)
                own_fields={'user_id':100,'score':2_039_397,'relative_text':'领先400740',
                            'new_score_open':True,'score_version':42}
                other_fields={'user_id':101,'score':1_638_657,'score_version':42}
                message.scores=[BattleScore(**(own_fields|own)),BattleScore(**(other_fields|other))]
                event.payload=bytes(message)
                self.assertIsNone(decode_pk(event,ROOM,NOW)['scores'][0]['value'])

    def test_verified_team_total_is_independent_of_the_numeric_gap_label(self):
        event=frame('score');message=BattleLive().parse(event.payload);score=message.scores[0]
        score.team_text='落后775561';score.team_relative=True;score.team_score=721704
        score.new_score_open=True;score.score_version=533
        event.payload=bytes(message)
        team=decode_pk(event,ROOM,NOW)['scores'][0]
        self.assertEqual((team['team_value'],team['team_display']),('721704','落后775561'))
        score.new_score_open=False
        event.payload=bytes(message)
        self.assertIsNone(decode_pk(event,ROOM,NOW)['scores'][0]['team_value'])
        score.new_score_open=True;score.team_score=0
        event.payload=bytes(message)
        self.assertIsNone(decode_pk(event,ROOM,NOW)['scores'][0]['team_value'])


class PKMonitorTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.db=Database(self.directory.name)
        iid=self.db.add_streamer({'web_rid':'123','anchor_id':'100','nickname':'test','url':'https://live.douyin.com/123','avatar':''})
        self.streamer=next(s for s in self.db.streamers() if s['id']==iid);self.monitor=PKMonitor(self.db)
    def tearDown(self):self.db.close();self.directory.cleanup()
    def observe(self,kind='start',at=NOW,battle=300,**kw):
        return self.monitor.observe(self.streamer,ROOM,decode_pk(frame(kind,battle,at,**kw),ROOM,at),NOW-2,at)

    def observe_live_scores(self, own, *, at=NOW, battle=300, since=NOW-2, method='WebcastLinkMicMethod'):
        event=frame('score',battle,at)
        message=BattleLive().parse(event.payload)
        message.scores=[own,LiveScore(user_id=101,score=10083126,blur='100万+',large=True,
                                     new_score_open=True,score_version=42)]
        event.method=method
        event.payload=bytes(message)
        return self.monitor.observe(self.streamer,ROOM,decode_pk(event,ROOM,at),since,at)

    def test_same_revision_open_display_keeps_each_verified_personal_score(self):
        self.observe_live_scores(LiveScore(user_id=100,score=25311895,blur='100万+',large=True,
                                           new_score_open=True,score_version=42))
        self.observe_live_scores(LiveScore(user_id=100,blur='100万+',large=True,new_score_open=True,
                                           score_version=42),at=NOW+1,method='LinkMicMethod')
        current=self.monitor.snapshot(self.streamer,'200',detail=True)['current']
        self.assertEqual(current['own_score'],'25311895')
        self.assertEqual([p['score']['value'] for p in current['players']],['25311895','10083126'])

    def test_same_revision_directional_display_keeps_the_verified_personal_score(self):
        self.observe_live_scores(LiveScore(user_id=100,score=12_004_969,relative_text='领先100万+',
                                           new_score_open=True,score_version=42))
        self.observe_live_scores(LiveScore(user_id=100,relative_text='领先100万+',
                                           new_score_open=True,score_version=42),at=NOW+1,method='LinkMicMethod')
        self.assertEqual(self.monitor.snapshot(self.streamer,'200',detail=True)['current']['own_score'],'12004969')
        self.observe_live_scores(LiveScore(user_id=100,relative_text='领先100万+',
                                           new_score_open=True,score_version=43),at=NOW+2)
        self.assertIsNone(self.monitor.snapshot(self.streamer,'200',detail=True)['current']['own_score'])

    def test_same_revision_numeric_gap_keeps_live_score_without_promoting_it_to_final(self):
        self.observe_live_scores(LiveScore(user_id=100,score=2_039_397,score_version=42))
        self.observe_live_scores(LiveScore(user_id=100,relative_text='落后8043729',
                                           new_score_open=True,score_version=42),at=NOW+1)
        self.assertEqual(self.monitor.snapshot(self.streamer,'200',detail=True)['current']['own_score'],'2039397')
        event=frame('finish',at=NOW+2)
        message=BattleFinish().parse(event.payload)
        message.scores=[BattleScore(user_id=100,relative_text='领先400740',rank=1,new_score_open=True,score_version=42),
                        BattleScore(user_id=101,score=1_638_657,rank=2,score_version=42)]
        event.payload=bytes(message)
        self.monitor.observe(self.streamer,ROOM,decode_pk(event,ROOM,NOW+2),NOW-2,NOW+2)
        self.assertIsNone(self.monitor.storage.get('100','200','300')['own_score'])

        message.common.create_time=int((NOW+3)*1000)
        message.scores[0].score=2_039_397
        event.msg_id=int((NOW+3)*1000)
        event.payload=bytes(message)
        self.monitor.observe(self.streamer,ROOM,decode_pk(event,ROOM,NOW+3),NOW-2,NOW+3)
        self.assertEqual(self.monitor.storage.get('100','200','300')['own_score'],'2039397')
        summary=self.monitor.storage.session_summary('100','200')
        self.assertEqual((summary['wins'],summary['confirmed_scored_rounds'],summary['cumulative_score']),(1,1,'2039397'))

    def test_no_reuse_without_matching_open_personal_score_revision(self):
        cases=[
            ('new revision', {'new_score_open':True,'score_version':43}),
            ('missing revision', {'new_score_open':True}),
            ('missing opening permission', {'score_version':42}),
            ('explicit scalar', {'new_score_open':True,'score_version':42,'score':1000000}),
            ('unknown display scheme', {'new_score_open':True,'score_version':42,'relative_text':'落后约100万'}),
        ]
        for index,(case,metadata) in enumerate(cases):
            with self.subTest(case=case):
                at=NOW+400*index
                battle=300+index
                self.observe_live_scores(LiveScore(user_id=100,score=25311895,blur='100万+',large=True,
                                                   new_score_open=True,score_version=42),at=at,battle=battle)
                self.observe_live_scores(LiveScore(user_id=100,blur='100万+',large=True,**metadata),at=at+1,battle=battle)
                current=self.monitor.snapshot(self.streamer,'200',detail=True)['current']
                self.assertIsNone(current['own_score'])
                self.assertEqual(current['players'][1]['score']['value'],'10083126')

    def test_rank_only_packet_does_not_advance_the_verified_personal_revision(self):
        self.observe_live_scores(LiveScore(user_id=100,score=25311895,score_version=41))
        self.observe_live_scores(LiveScore(user_id=100,rank=1,score_version=42),at=NOW+1)
        self.observe_live_scores(LiveScore(user_id=100,blur='100万+',new_score_open=True,score_version=42),at=NOW+2)
        self.assertIsNone(self.monitor.snapshot(self.streamer,'200',detail=True)['current']['own_score'])

    def test_open_display_after_reconnect_or_first_finish_does_not_confirm_a_score(self):
        for index,terminal in enumerate((False,True)):
            with self.subTest(terminal=terminal):
                at=NOW+400*index
                battle=300+index
                self.observe_live_scores(LiveScore(user_id=100,score=25311895,score_version=42),at=at,battle=battle)
                incomplete={'user_id':100,'blur':'100万+','new_score_open':True,'score_version':42}
                if terminal:
                    event=frame('finish',battle,at+1)
                    message=BattleFinish().parse(event.payload)
                    message.scores[0]=BattleScore(**incomplete)
                    event.payload=bytes(message)
                    self.monitor.observe(self.streamer,ROOM,decode_pk(event,ROOM,at+1),NOW-2,at+1)
                else:
                    self.observe_live_scores(LiveScore(**incomplete),at=at+1,battle=battle,since=at+1)
                self.assertIsNone(self.monitor.snapshot(self.streamer,'200',detail=True)['current']['own_score'])

    def test_start_scores_final_dedupe_and_no_gift_side_effect(self):
        self.observe();self.assertFalse(self.observe());self.observe('score',NOW+1)
        self.observe('finish',NOW+300)
        value=self.monitor.snapshot(self.streamer,'200',detail=True)
        self.assertEqual(value['current']['own_score'],'25311895');self.assertEqual(value['summary']['wins'],1)
        self.assertEqual(value['summary']['cumulative_score'],'25311895')
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM pk_rounds').fetchone()[0],1)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM gifts').fetchone()[0],0)
    def test_score_checkpoint_coalesces_and_unchanged_scores_do_not_write(self):
        with patch.object(self.monitor.storage,'save',wraps=self.monitor.storage.save) as save:
            self.observe()
            for i in range(1,30):self.observe('score',NOW+i,score=100+i)
            self.monitor.flush(NOW+29);self.assertEqual(save.call_count,1)
            self.monitor.flush(NOW+30);self.assertEqual(save.call_count,2)
            self.observe('score',NOW+31,score=129);self.monitor.flush(NOW+60)
            self.assertEqual(save.call_count,2)
    def test_late_finish_updates_old_round_without_replacing_new(self):
        self.observe();self.observe('score',NOW+1)
        event=decode_pk(frame(battle=301,at=NOW+400),ROOM,NOW+400);event['started_at']=NOW+400
        self.monitor.observe(self.streamer,ROOM,event,NOW+399,NOW+400)
        self.observe('finish',NOW+300)
        self.assertEqual(self.monitor.snapshot(self.streamer,'200',detail=True)['current']['battle_id'],'301')
        self.assertEqual(self.monitor.storage.get('100','200','300')['state'],'finished')

    def test_new_round_after_reconnect_does_not_inherit_the_previous_gap(self):
        from live_monitor.pk_contributions import (
            ARMIES_METHOD, AnchorArmy, ArmiesMessage, UserArmies, UserArmy,
        )

        self.observe()
        self.observe('finish', NOW + 300)
        feed = object()
        event = decode_pk(frame(battle=301, at=NOW + 400), ROOM, NOW + 400)
        event.update(started_at=NOW + 400, scheduled_end=NOW + 700)
        self.monitor.observe(self.streamer, ROOM, event, NOW + 399, NOW + 400, feed)
        current = self.monitor.snapshot(self.streamer, '200', detail=True)['current']
        self.assertTrue(current['start_observed'])
        self.assertFalse(current['coverage_gap'])
        # An old physical feed cannot update the new round, even with a later score.
        old = decode_pk(frame('score', battle=301, at=NOW + 401), ROOM, NOW + 401)
        self.assertFalse(self.monitor.observe(self.streamer, ROOM, old, NOW - 2, NOW + 401, object()))
        snapshot = ArmiesMessage(
            common=Common(room_id=200, msg_id=70, create_time=int((NOW + 401) * 1000)),
            sides=[AnchorArmy(anchor_id=key, members=UserArmies(users=[
                UserArmy(user_id=key + 200, nickname='test', score=1)
            ])) for key in (100, 101)],
        )
        with patch('time.time', return_value=NOW + 401):
            self.monitor.consume(self.streamer, SimpleNamespace(method=ARMIES_METHOD, payload=bytes(snapshot)),
                                 ROOM, NOW + 399, feed)
        event = decode_pk(frame('score', battle=301, at=NOW + 402), ROOM, NOW + 402)
        event.update(started_at=NOW + 400, scheduled_end=NOW + 700)
        self.monitor.observe(self.streamer, ROOM, event, NOW + 399, NOW + 402, feed)
        current = self.monitor.snapshot(self.streamer, '200', detail=True)['current']
        self.assertEqual(set(current['observed_contribution_ranks']), {'100', '101'})

    def test_login_socket_uses_physical_start_even_when_ledger_start_predates_guest(self):
        from live_monitor.collector import RoomWorker
        from live_monitor.message_api import FeedClock

        self.observe()
        worker = RoomWorker(SimpleNamespace(db=self.db, pk=self.monitor), self.streamer)
        worker.state['room_id'] = '200'
        worker.message_socket = SimpleNamespace(feed_clock=FeedClock())
        with patch('time.time', return_value=NOW + 8):
            worker.opened()
            worker.process(frame('score', at=NOW + 8, score=99), ROOM, NOW - 120)
        current = self.monitor.snapshot(self.streamer, '200', detail=True)['current']
        self.assertEqual(current['own_score'], '99')
        self.assertTrue(current['coverage_gap'])
        with patch('time.time', return_value=NOW + 11):
            worker.message_socket = SimpleNamespace(feed_clock=FeedClock())
            worker.opened()
            worker.process(frame('score', at=NOW + 11, score=100), ROOM, NOW - 120)
        self.assertEqual(self.monitor.snapshot(self.streamer, '200', detail=True)['current']['own_score'], '100')

    def test_same_round_late_start_supplies_identity_without_rewinding_new_score(self):
        self.observe('score',NOW+1,score=234)
        self.observe('start',NOW+.1)
        current=self.monitor.snapshot(self.streamer,'200',detail=True)['current']
        self.assertEqual(current['own_score'],'234');self.assertTrue(current['start_observed'])
        self.assertEqual(current['platform_clock_at'],NOW+1)
        self.assertFalse(self.observe('score',NOW+.5,score=100))
    def test_late_start_cannot_reclassify_a_mid_round_join_as_complete(self):
        event=decode_pk(frame('score',at=NOW+100),ROOM,NOW+100)
        self.monitor.observe(self.streamer,ROOM,event,NOW+90,NOW+100)
        event=decode_pk(frame('start',at=NOW+.1),ROOM,NOW+101)
        self.monitor.observe(self.streamer,ROOM,event,NOW+90,NOW+101)
        self.assertFalse(self.monitor.snapshot(self.streamer,'200',detail=True)['current']['start_observed'])
    def test_missing_final_not_live_score_unknown_and_restart_marks_gap(self):
        self.observe();self.observe('score',NOW+1)
        event=decode_pk(frame('finish',at=NOW+300),ROOM,NOW+300);event['scores']=[]
        self.monitor.observe(self.streamer,ROOM,event,NOW-2,NOW+300)
        current=self.monitor.snapshot(self.streamer,'200',detail=True)['current']
        self.assertIsNone(current['own_score']);self.assertEqual(current['result'],'unknown')
        self.observe('score',NOW+401,battle=301);self.monitor.flush(NOW+450)
        restarted=PKMonitor(self.db).snapshot(self.streamer,'200',detail=True)['current']
        self.assertEqual(restarted['state'],'interrupted');self.assertTrue(restarted['coverage_gap'])
    def test_multiplayer_ordinal_is_not_forced_loss_and_hidden_not_statistics(self):
        self.observe()
        event=decode_pk(frame('finish',at=NOW+300,hidden=True),ROOM,NOW+300)
        event['players'].append({'anchor_id':'102','nickname':'third','avatar':'','team_id':None})
        event['scores'].append({'anchor_id':'102','value':'30','rank':3})
        self.monitor.observe(self.streamer,ROOM,event,NOW-2,NOW+300)
        s=self.monitor.snapshot(self.streamer,'200',detail=True)
        self.assertEqual(s['current']['result'],'unknown');self.assertIsNone(s['summary']['cumulative_score'])
    def test_missing_terminal_marks_incomplete_after_deadline_and_persists_immediately(self):
        self.observe();self.observe('score',NOW+290);self.monitor.flush(NOW+320)
        self.monitor.flush(NOW+331)
        row=self.monitor.storage.get('100','200','300');self.assertEqual(row['state'],'interrupted')
        summary=self.monitor.storage.session_summary('100','200')
        self.assertEqual(row['result'],'unknown');self.assertIsNone(summary['cumulative_score'])
        self.assertEqual((summary['unknown_results'],summary['interrupted_rounds']),(1,1))
    def test_pk_parser_failure_does_not_interrupt_existing_gift_dispatch(self):
        with patch('live_monitor.pk_monitor.decode_pk',side_effect=ValueError('bad PK')):
            self.assertFalse(self.monitor.consume(self.streamer,frame(),ROOM,NOW-2))
        self.assertEqual(self.monitor.statistics()['parse_errors'],1)
    def test_native_two_teams_result_is_confirmed_without_adding_team_points_twice(self):
        self.observe()
        event=decode_pk(frame('finish',at=NOW+300),ROOM,NOW+300)
        for i,p in enumerate(event['players']):p['team_id']=str(7+i)
        for i,s in enumerate(event['scores']):
            s.update(team_value=str(500-i*100),team_rank=i+1);s['present_fields']+=['team_value','team_rank']
        self.monitor.observe(self.streamer,ROOM,event,NOW-2,NOW+300)
        current=self.monitor.snapshot(self.streamer,'200',detail=True)['current'];self.assertEqual(current['result'],'win')
        self.assertEqual(current['own_score'],'25311895')


if __name__=='__main__':unittest.main()
