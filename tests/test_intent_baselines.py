"""Independent expected quantities across intentional gaps and day boundaries."""
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
import tempfile,time,unittest
from unittest.mock import patch
from live_monitor.database import Database
from live_monitor.reporting import day_key
from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,User


@contextmanager
def ledger():
    with tempfile.TemporaryDirectory() as directory:
        db=Database(directory)
        key=db.add_streamer({'web_rid':'100001','anchor_id':'900','nickname':'synthetic','url':'https://live.douyin.com/100001'})
        try:yield db,key,directory
        finally:db.close()


def gift(raw,at,group=1):
    return GiftMessage(common=Common(room_id=801,create_time=int(at)),group_id=group,repeat_count=raw,
        gift_id=9,gift=GiftStruct(id=9,name='synthetic',diamond_count=3),user=User(id=42),to_user=User(id=900))


class IntentBaselineTests(unittest.TestCase):
    def test_new_timestamps_cannot_allocate_gap_to_new_day_or_count_it_twice(self):
        with ledger() as (db,key,_):
            zone=timezone(timedelta(hours=8));today=datetime.now(zone).date()
            base=datetime.combine(today,datetime.min.time(),zone).timestamp()+86398
            epoch=base+3;actual=[]
            for raw,stamp,cutoff in [(5,base,None),(99,base+4,epoch),(100,base+5,epoch),
                (99,base+6,epoch),(130,base+104,base+103),(129,base+105,base+103),(133,base+106,base+103)]:
                with patch('live_monitor.database.time.time',return_value=stamp):
                    actual.append(db.gift(key,'801',gift(raw,stamp),str(stamp),0,'900',intent_since=cutoff))
            self.assertEqual(actual,[5,0,1,0,0,0,3])
            days={r['day']:(r['quantity'],r['known_diamonds']) for r in db.connection.execute('SELECT * FROM daily_gifts')}
            self.assertEqual(days[day_key(base)],(5,15));self.assertEqual(days[day_key(base+4)],(4,12))
            self.assertEqual(db.gift_totals(key,'801')['quantity'],9)

    def test_first_unknown_cumulative_uses_baseline_and_persists_through_restart(self):
        with ledger() as (db,key,directory):
            stamp=time.time()+1;epoch=stamp-1
            self.assertEqual(db.gift(key,'801',gift(40,stamp),1,0,'900',intent_since=epoch),0)
            self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],0)
            db.close();db.__init__(directory)
            self.assertEqual(db.gift(key,'801',gift(39,stamp),2,0,'900',intent_since=epoch),0)
            self.assertEqual(db.gift(key,'801',gift(43,stamp),3,0,'900',intent_since=epoch),3)
            self.assertEqual(db.gift(key,'801',gift(43,stamp),3,0,'900',intent_since=epoch),0)
            self.assertEqual(db.gift_totals(key,'801')['quantity'],3)

    def test_existing_upgrade_offset_is_rebased_once_without_rewriting_old_quantity(self):
        with ledger() as (db,key,_):
            stamp=time.time();db.legacy_message_rooms.add('801')
            with db.connection:
                db.connection.execute('INSERT INTO gift_counter_baselines(event_key,quantity,at) VALUES(?,?,?)',
                    ('801:9:'+__import__('hashlib').sha256((db.salt+'42').encode()).hexdigest()+':900:1',40,stamp))
            self.assertEqual(db.gift(key,'801',gift(41,stamp),1,0,'900'),1)
            epoch=stamp+1
            with patch('live_monitor.database.time.time',return_value=stamp+2):
                self.assertEqual(db.gift(key,'801',gift(99,stamp+2),2,0,'900',intent_since=epoch),0)
                self.assertEqual(db.gift_totals(key,'801')['quantity'],1)
                self.assertEqual(db.gift(key,'801',gift(100,stamp+2),3,0,'900',intent_since=epoch),1)
            self.assertEqual(db.gift_totals(key,'801')['quantity'],2)

    def test_old_nonempty_baseline_columns_survive_schema_upgrade(self):
        with ledger() as (db,_,directory):
            with db.connection:
                db.connection.execute('ALTER TABLE gift_counter_baselines DROP COLUMN intent_at')
                db.connection.execute('ALTER TABLE gift_counter_baselines DROP COLUMN base_quantity')
                db.connection.execute('INSERT INTO gift_counter_baselines VALUES(?,?,?)',('old-key',44,time.time()))
            original=tuple(db.connection.execute('SELECT * FROM gift_counter_baselines').fetchone())
            db.close();db.__init__(directory)
            row=db.connection.execute('SELECT * FROM gift_counter_baselines').fetchone()
            self.assertEqual(tuple(row)[:3],original);self.assertIsNone(row['intent_at']);self.assertEqual(row['base_quantity'],0)
