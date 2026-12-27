import tempfile
import unittest

from live_monitor.database import Database
from live_monitor.pk_storage import PKStorage


class PKStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.db=Database(self.directory.name);self.store=PKStorage(self.db)
        self.identifier=self.db.add_streamer({'web_rid':'123','anchor_id':'100','nickname':'测试主播','url':'https://live.douyin.com/123','avatar':''})
    def tearDown(self):self.db.close();self.directory.cleanup()
    def row(self,battle='1',**fields):
        return {'anchor_id':'100','room_id':'200','battle_id':battle,'streamer_id':self.identifier,
                'first_observed_at':1700000000.,'started_at':1700000000.,'scheduled_end':1700000300.,
                'finished_at':1700000301.,'updated_at':1700000301.,'state':'finished','result':'unknown','own_score':None,
                'players':[{'anchor_id':'100','nickname':'测试主播'},{'anchor_id':'101','nickname':'对手_%'}],**fields}
    def test_checkpoint_finish_and_replay_keep_one_row_and_do_not_change_gifts(self):
        self.store.save(self.row(state='active',finished_at=None));self.store.save(self.row(result='win',own_score='25311895'))
        self.store.save(self.row(result='win',own_score='25311895'))
        with self.db.lock:
            self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM pk_rounds').fetchone()[0],1)
            self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],0)
        self.assertEqual(self.store.latest('100','200')['own_score'],'25311895')
    def test_unknown_and_lower_bound_are_excluded_from_exact_statistics(self):
        self.store.save(self.row('1',result='win',own_score='1000001'))
        self.store.save(self.row('2',result='loss',own_score='0'))
        self.store.save(self.row('3',result='unknown',own_score=None))
        self.store.save(self.row('4',state='interrupted',own_score='99'))
        self.store.save(self.row('5',state='active',own_score='50'))
        s=self.store.session_summary('100','200')
        self.assertEqual((s['rounds'],s['wins'],s['losses'],s['unknown_results']),(5,1,1,2))
        self.assertEqual(s['cumulative_score'],'1000001');self.assertEqual(s['confirmed_scored_rounds'],2)
        self.assertEqual(s['average_score'],{'sum':'1000001','count':2});self.assertEqual(s['win_rate'],.5)
    def test_large_totals_use_integer_arithmetic_and_new_room_has_no_known_score(self):
        for i in range(2):self.store.save(self.row(str(i+1),own_score='9007199254740993000'))
        self.assertEqual(self.store.session_summary('100','200')['cumulative_score'],'18014398509481986000')
        self.assertIsNone(self.store.session_summary('100','201')['cumulative_score'])
    def test_history_identity_date_opponent_escaping_and_paging(self):
        for i in range(4):self.store.save(self.row(str(i+1)))
        r=self.store.history(streamer_id=self.identifier,day='2023-11-15',opponent='_%',page=2,page_size=2)
        self.assertEqual((r['total'],len(r['items'])),(4,2))
        self.assertEqual(self.store.history(opponent="' OR 1=1 --")['total'],0)
        with self.assertRaises(ValueError):self.store.history(streamer_id='fake')
        with self.assertRaises(ValueError):self.store.history(day='2023-02-30')
    def test_current_battle_is_separate_from_ended_history_and_zero_remains_exact(self):
        self.store.save(self.row('1',state='active',finished_at=None));self.store.save(self.row('2',result='draw',own_score='0'))
        h=self.store.history();self.assertEqual(h['total'],1);self.assertEqual(h['items'][0]['own_score'],'0')


if __name__=='__main__':unittest.main()
