"""Same verified anchor across legacy monitor IDs, without rewriting history."""
import tempfile
import time
import unittest
from unittest.mock import patch

from live_monitor.database import Database
from live_monitor.reporting import day_key
from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,User


class RetainedIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Database(self.tmp.name)
        self.now=time.time()-2
        self.old=self.db.add_streamer(dict(web_rid='100001',anchor_id='900',nickname='合成同名',url='https://live.douyin.com/100001'))
        self.gift(self.old,1,3)
        self.db.remove_streamer(self.old)
        self.current='legacy-new-id'
        with self.db.connection:
            self.db.connection.execute("INSERT INTO streamers(id,web_rid,anchor_id,nickname,url,created_at,sort_order) VALUES(?,?,?,?,?,?,?)",(self.current,'100002','900','合成同名','https://live.douyin.com/100002',self.now,1))
        self.gift(self.current,2,2)

    def tearDown(self):
        self.db.close();self.tmp.cleanup()

    def gift(self,identifier,msg,count,price=100,recipient=900):
        struct=GiftStruct(id=7,name='合成礼物',combo=True,type=1)
        if price is not None:struct.diamond_count=price
        message=GiftMessage(common=Common(room_id=800,create_time=int(self.now),msg_id=msg),gift_id=7,gift=struct,
                            user=User(id=42,nick_name='合成用户'),to_user=User(id=recipient),group_id=msg,total_count=count)
        return self.db.gift(identifier,'800',message,msg,0,'900','room')

    def test_legacy_removed_and_current_report_as_one_verified_anchor(self):
        rows=self.db.reports('day',day_key(self.now))['rows']
        self.assertEqual(len(rows),1)
        self.assertEqual((rows[0]['id'],rows[0]['quantity'],rows[0]['known_diamonds']),(self.current,5,500))
        self.assertEqual(set(rows[0]['history_ids']),{self.old,self.current})
        for period,value in [('week',day_key(self.now)),('month',day_key(self.now)[:7])]:
            self.assertEqual(self.db.reports(period,value)['rows'][0]['known_diamonds'],500)

    def test_detail_history_donors_and_today_use_the_same_identity(self):
        self.assertEqual(self.db.today_totals(self.current)['quantity'],5)
        self.assertEqual(self.db.gift_summary(self.current,'800')[0]['quantity'],5)
        self.assertEqual(self.db.gift_summary(self.current,'800')[0]['senders'],1)
        self.assertEqual(self.db.gift_totals(self.current,'800')['quantity'],5)
        self.assertEqual(self.db.detail(self.current,1,'800')['gift_totals']['quantity'],5)
        history=self.db.gift_records(self.current)
        self.assertEqual(history['total'],2)

    def test_old_combo_replay_then_increment_is_not_counted_twice(self):
        self.db.today_totals(self.current);self.db.gift_summary(self.old,'800')
        self.assertEqual(self.gift(self.current,1,3),0)
        self.assertEqual(self.gift(self.current,1,5),2)
        self.assertEqual(self.db.today_totals(self.current)['quantity'],7)
        self.assertEqual(self.db.gift_summary(self.old,'800')[0]['quantity'],7)
        self.db.close();self.db=Database(self.tmp.name)
        self.assertEqual(self.db.reports('day',day_key(self.now))['rows'][0]['quantity'],7)
        self.assertEqual(self.gift(self.current,1,5),0)

    def test_different_or_unknown_anchor_ids_never_merge_by_name(self):
        self.db.add_streamer(dict(web_rid='100003',anchor_id='901',nickname='合成同名',url='https://live.douyin.com/100003'))
        for i in range(2):
            self.db.add_streamer(dict(web_rid=str(100004+i),anchor_id='0',nickname='合成同名',url=f'https://live.douyin.com/{100004+i}'))
        self.assertEqual(len(self.db.reports()['rows']),4)
        self.db.remove_streamer(self.current)
        rows=self.db.reports()['rows'];group=next(r for r in rows if r['anchor_id']=='900')
        self.assertTrue(group['removed']);self.assertEqual(group['quantity'],5)

    def test_report_reads_keep_all_original_records_and_archived_totals(self):
        before=[tuple(r) for r in self.db.connection.execute('SELECT * FROM gifts ORDER BY event_key')]
        with self.db.connection:
            self.db.connection.execute('INSERT INTO daily_gifts VALUES(?,?,?,?,?,?,?,?)',(self.old,'2026-01-01','archive','合成旧日汇总','anchor',10,1000,0))
        self.assertEqual(self.db.reports('month','2026-01')['rows'][0]['known_diamonds'],1000)
        self.assertEqual([tuple(r) for r in self.db.connection.execute('SELECT * FROM gifts ORDER BY event_key')],before)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM streamers').fetchone()[0],2)

    def test_current_scope_filters_both_histories_and_unknown_price_stays_unknown(self):
        self.gift(self.old,3,4,None)
        self.gift(self.old,4,6,20,recipient=901)
        anchor=self.db.today_totals(self.current)
        self.assertEqual((anchor['quantity'],anchor['known_diamonds'],anchor['unpriced_quantity']),(9,500,4))
        self.db.set_gift_scope(self.current,'room')
        room=self.db.today_totals(self.current)
        self.assertEqual((room['quantity'],room['known_diamonds'],room['unpriced_quantity']),(15,620,4))

    def test_snapshot_history_and_interruption_recovery_keep_original_timings(self):
        self.db.snapshot(dict(id=self.old,room_id='800',online=88,hour_start=int(self.now//3600)*3600,popularity=123,supporters=4))
        self.assertEqual(self.db.latest(self.current)['online'],88)
        with patch('time.time',return_value=time.time()+1):
            self.assertTrue(self.db.trends([self.current])['series'][0]['points'])
        self.db.record_capture(self.old,'paused',at=self.now-60);self.db.record_capture(self.old,None,at=self.now-30)
        self.assertEqual(self.db.interruptions(self.current)['total'],1)

    def test_newly_verified_identity_invalidates_previously_separate_caches(self):
        with self.db.connection:self.db.connection.execute("UPDATE streamers SET anchor_id='0' WHERE id=?",(self.current,))
        self.assertEqual(self.db.today_totals(self.current)['quantity'],2)
        self.db.update_streamer(self.current,dict(anchor_id='900',nickname='合成已核验'))
        self.assertEqual(self.db.today_totals(self.current)['quantity'],5)
