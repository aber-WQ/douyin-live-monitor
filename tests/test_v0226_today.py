import tempfile,time,unittest
from unittest.mock import patch
from live_monitor.database import Database
from live_monitor.diagnostics import RoomDiagnostics
from live_monitor.reporting import day_key,day_start
from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,User,PayGrade

class ActivityTests(unittest.TestCase):
    def test_only_committed_current_day_deltas_advance_feedback(self):
        d=RoomDiagnostics();day='2026-11-27'
        d.stored_gift(1,7,'花','2026-11-26','2026-11-26','anchor')
        old=d.gift_activity('2026-11-26','anchor')
        d.stored_gift(98,7,'花',day,day,'anchor')
        new=d.gift_activity(day,'anchor')
        self.assertEqual((new['epoch'],new['sequence'],new['totals'][0]['quantity']),(old['epoch'],2,98))
        d.stored_gift(5,8,'车','2026-11-26',day,'anchor')
        self.assertEqual(d.gift_activity(day,'anchor'),new)
        self.assertEqual(d.snapshot()['stored_quantity'],104)
        self.assertEqual(d.gift_activity(day,'room')['totals'],[])

    def test_real_transaction_exposes_the_same_allocation_day_as_rollup_parts(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(directory)
            try:
                iid=db.add_streamer(dict(web_rid='100001',anchor_id='900',nickname='合成',url='https://live.douyin.com/100001'))
                edge=day_start(day_key(time.time()))
                for i,(at,n,expected) in enumerate([(edge-2,1,1),(edge+2,99,98),(edge+3,99,0)]):
                    msg=GiftMessage(common=Common(msg_id=i+1,room_id=800,create_time=int(at)),gift_id=7,
                        gift=GiftStruct(id=7,name='花',diamond_count=10),user=User(id=42),to_user=User(id=900),group_id=88,repeat_count=n)
                    with patch('time.time',return_value=at+1):
                        self.assertEqual(db.gift(iid,'800',msg,i+1,0,'900'),expected)
                        self.assertEqual(db.last_gift_allocation_day(),day_key(at) if expected else None)
                parts=[tuple(r) for r in db.connection.execute('SELECT day,quantity FROM rollup_parts ORDER BY day')]
                self.assertEqual([r[1] for r in parts],[1,98])
            finally:db.close()


class TodayQueryTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.db=Database(self.directory.name)
        self.ids=[self.db.add_streamer(dict(web_rid=str(100001+i),anchor_id=str(900+i),nickname='合成'+str(i),url='https://live.douyin.com/'+str(100001+i))) for i in range(2)]
        self.edge=day_start(day_key(time.time()));self.day=day_key(self.edge);self.message_id=0

    def tearDown(self):
        self.db.close();self.directory.cleanup()

    def gift(self,iid=None,*,at=None,n=1,group=88,gift=7,sender=42,recipient=900,price=10,room='800',name='甲'):
        self.message_id+=1;at=self.edge+10 if at is None else at
        msg=GiftMessage(common=Common(msg_id=self.message_id,room_id=int(room),create_time=int(at)),gift_id=gift,
            gift=GiftStruct(id=gift,name='花'+str(gift),diamond_count=price),user=User(id=sender,nick_name=name,pay_grade=PayGrade(level=20)),
            to_user=User(id=recipient),group_id=group,repeat_count=n)
        with patch('time.time',return_value=at+1):return self.db.gift(iid or self.ids[0],room,msg,self.message_id,0,'900','room')

    def test_detail_reuses_current_view_and_orders_metadata_on_tied_timestamps(self):
        for sender in range(1,8):
            self.gift(group=100+sender,n=sender,sender=sender,name=f"原名{sender}")
        self.gift(group=200,n=12,sender=7,name="改名")
        key=self.ids[0]
        at=self.edge+20
        cached=self.db.today_gift_views([key],now=at)[key]
        queries=[]
        self.db.readers.trace_callback=queries.append
        result=self.db.today_detail(key,include_senders=True,now=at)
        self.assertFalse(any("GROUP BY t.id,g.gift_id" in sql for sql in queries))
        self.assertEqual(result["gifts"],cached["gifts"])
        self.assertEqual(result["gift_totals"]["senders"],7)
        self.assertEqual(len(result["top_senders"]),5)
        top=result["top_senders"][0]
        self.assertEqual(top["quantity"],19)
        expected=self.db.connection.execute("SELECT sender_name FROM gifts WHERE sender_key=? ORDER BY updated_at DESC,event_key DESC LIMIT 1",(top["sender_key"],)).fetchone()[0]
        self.assertEqual(top["sender_name"],expected)
        self.gift(group=201,n=5,sender=7,name="后续",at=self.edge+15)
        newer=self.db.today_detail(key,include_senders=True,now=at)
        self.assertEqual(newer["top_senders"][0]["quantity"],24)
        self.assertEqual(newer["top_senders"][0]["sender_name"],"后续")

    def test_today_uses_day_allocations_across_sessions_and_matches_report_amounts(self):
        self.gift(at=self.edge-2,n=1)
        self.gift(at=self.edge+2,n=99)
        self.gift(at=self.edge+3,n=99)
        self.gift(group=89,n=5,room='801',gift=8)
        self.gift(group=90,n=7,recipient=999)
        views=self.db.today_gift_views(self.ids,now=self.edge+30)
        row=views[self.ids[0]];total=row['today_gifts']
        self.assertEqual(sum(g['quantity'] for g in row['gifts']),103)
        self.assertEqual((total['quantity'],total['known_diamonds']),(103,1030))
        self.assertEqual(total,self.db.today_totals(self.ids[0],now=self.edge+30))
        detail=self.db.today_detail(self.ids[0],now=self.edge+30,include_senders=True)
        self.assertEqual(detail['gift_totals']['senders'],1)
        self.assertEqual(detail['top_senders'][0]['quantity'],103)
        group=next(g for g in detail['recent_gifts'] if g['combo_quantity']==99)
        self.assertEqual(group['quantity'],98)
        self.assertEqual(views[self.ids[1]]['gifts'],[])
        self.db.set_gift_scope(self.ids[0],'room')
        room=self.db.today_gift_views(self.ids,now=self.edge+30)[self.ids[0]]
        self.assertEqual(sum(g['quantity'] for g in room['gifts']),110)
        self.assertEqual(room['today_gifts'],self.db.today_totals(self.ids[0],now=self.edge+30))

    def test_unrelated_writes_keep_summary_and_details_cached_metadata_refreshes_details(self):
        self.gift()
        first=self.db.today_gift_views(self.ids,now=self.edge+30)
        detail=self.db.today_detail(self.ids[0],now=self.edge+30)
        self.gift(self.ids[1],group=99,recipient=901)
        next_view=self.db.today_gift_views(self.ids,now=self.edge+30)
        self.assertIs(first[self.ids[0]],next_view[self.ids[0]])
        self.assertIs(detail,self.db.today_detail(self.ids[0],now=self.edge+30))
        self.gift(name='改名')
        refreshed=self.db.today_detail(self.ids[0],now=self.edge+30)
        self.assertIsNot(detail,refreshed)
        self.assertEqual(refreshed['recent_gifts'][0]['sender_name'],'改名')
        self.assertIs(next_view[self.ids[0]],self.db.today_gift_views(self.ids,now=self.edge+30)[self.ids[0]])

    def test_new_curve_sample_refreshes_legacy_detail_without_expiring_gift_only_views(self):
        at=int(time.time()//5)*5+1;iid=self.ids[0]
        with patch('time.time',return_value=at):
            self.db.snapshot({'id':iid,'room_id':'800','online':1})
            first=self.db.detail(iid,1,'800',include_senders=False)
            gift_only=self.db.detail(iid,1,'800',include_points=False,include_senders=False)
            today=self.db.today_gift_views([iid])[iid]
        with patch('time.time',return_value=at+1):
            self.db.snapshot({'id':iid,'room_id':'800','online':2})
            second=self.db.detail(iid,1,'800',include_senders=False)
            self.assertEqual(first['points'][-1]['online'],1)
            self.assertEqual(second['points'][-1]['online'],2)
            self.assertIs(gift_only,self.db.detail(iid,1,'800',include_points=False,include_senders=False))
            self.assertIs(today,self.db.today_gift_views([iid])[iid])

    def test_same_anchor_readded_uses_original_history_without_changing_rows(self):
        self.gift(n=3)
        old=self.ids[0];before=[tuple(r) for r in self.db.connection.execute('SELECT * FROM gifts')]
        self.db.remove_streamer(old)
        current=self.db.add_streamer(dict(web_rid='100001',anchor_id='900',nickname='新合成',url='https://live.douyin.com/100001'))
        row=self.db.today_gift_views([current],now=self.edge+30)[current]
        self.assertEqual(row['today_gifts']['quantity'],3)
        self.assertEqual(row['gifts'][0]['quantity'],3)
        self.assertEqual(before,[tuple(r) for r in self.db.connection.execute('SELECT * FROM gifts')])
