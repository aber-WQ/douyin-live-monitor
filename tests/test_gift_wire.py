"""Accounting wire equivalence, including fields that must remain unknown."""
import random
import tempfile
import time
import unittest
from datetime import datetime,timedelta
from unittest.mock import patch

from live_monitor.database import Database,SHANGHAI,gift_rejection
from live_monitor.gift_accounting import counter,describe,evidence
from live_monitor.gift_wire import AccountingGiftMessage,LightGiftMessage,LightCommon,GiftUser
from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,User,PayGrade,Image


class GiftWireTests(unittest.TestCase):
    def sample(self,n,price=1):
        gift=GiftStruct(id=3992,name='合成人气票',combo=bool(n%2),type=n%5,
                        image=Image(url_list_list=['https://example.invalid/gift.png']),
                        icon=Image(url_list_list=['https://example.invalid/icon.png']))
        if price is not None:gift.diamond_count=price
        user=User(id=9007199254740993+n,nick_name='合成发送者',pay_grade=PayGrade(level=50))
        if n%3==0:user=User(id_str=str(9007199254740993+n),nick_name='仅字符串身份')
        return GiftMessage(common=Common(msg_id=7000000000000000000+n,room_id=800,create_time=int(time.time())+1),
            gift_id=3992,gift=gift,user=user,to_user=User(id=900,nick_name='合成主播'),
            group_id=10000+n,group_count=2,repeat_count=n+1,combo_count=n+2,total_count=n+3,repeat_end=n%2)

    def test_original_and_accounting_codec_preserve_every_ledger_input(self):
        randomizer=random.Random(291)
        for n in range(64):
            with self.subTest(n=n):
                wire=bytes(self.sample(n,randomizer.choice([None,0,1,99,19999])))
                old=GiftMessage().parse(wire);new=AccountingGiftMessage().parse(wire)
                self.assertEqual(describe(old,'synthetic-salt',str(n)),describe(new,'synthetic-salt',str(n)))
                self.assertEqual(counter(old),counter(new));self.assertEqual(evidence(old,'repeat_count'),evidence(new,'repeat_count'))
                self.assertEqual(gift_rejection(old,'800',0,'900'),gift_rejection(new,'800',0,'900'))
                self.assertEqual((old.common.msg_id,old.common.room_id,old.common.create_time),(new.common.msg_id,new.common.room_id,new.common.create_time))

    def test_missing_price_and_sender_level_remain_unknown(self):
        wire=bytes(GiftMessage(common=Common(msg_id=1,room_id=800),gift_id=3992,gift=GiftStruct(id=3992),user=User(id=42),repeat_count=1))
        old=GiftMessage().parse(wire);new=AccountingGiftMessage().parse(wire)
        self.assertEqual(describe(old,'salt','1'),describe(new,'salt','1'))
        data=describe(new,'salt','1');self.assertIsNone(data.price);self.assertIsNone(data.sender_level)

    def test_old_then_new_codec_replay_and_cross_midnight_keep_same_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(directory)
            identifier=db.add_streamer({'web_rid':'100001','anchor_id':'900','nickname':'合成','url':'https://live.douyin.com/100001'})
            start=(datetime.now(SHANGHAI)-timedelta(days=1)).replace(hour=23,minute=59,second=50,microsecond=0).timestamp()
            first=self.sample(0);first.common.create_time=int(start);first.repeat_count=2
            second=self.sample(0);second.common.create_time=int(start+20);second.common.msg_id+=1;second.repeat_count=5
            with patch('time.time',return_value=start):
                self.assertEqual(db.gift(identifier,'800',GiftMessage().parse(bytes(first)),'1',0,'900'),2)
            with patch('time.time',return_value=start+20):
                self.assertEqual(db.gift(identifier,'800',AccountingGiftMessage().parse(bytes(second)),'2',0,'900'),3)
                self.assertEqual(db.gift(identifier,'800',AccountingGiftMessage().parse(bytes(first)),'1',0,'900'),0)
            rows=db.connection.execute('SELECT day,SUM(quantity),SUM(known_diamonds) FROM daily_gifts GROUP BY day ORDER BY day').fetchall()
            self.assertEqual([tuple(r)[1:] for r in rows],[(2,2),(3,3)])
            self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],1)
            db.close()

    def test_light_field_five_is_recipient_and_not_a_sender(self):
        message=LightGiftMessage().parse(bytes(LightGiftMessage(common=LightCommon(room_id=800),to_user_id=900,count=1)))
        self.assertEqual(message.to_user_id,900);self.assertFalse(message.common.user.id or message.common.user.id_str)
        identified=LightGiftMessage(common=LightCommon(room_id=800,user=GiftUser(id=42)),to_user_id=900,count=1)
        self.assertEqual(LightGiftMessage().parse(bytes(identified)).common.user.id,42)
