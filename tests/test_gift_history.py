"""Gift valuation, metadata migration and complete retained-history regressions."""
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta

from live_monitor.database import Database, SHANGHAI, retention_cutoff
from live_monitor.vendor.douyin_proto import Common, GiftMessage, GiftStruct, PayGrade, User


class GiftHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.streamer = self.db.add_streamer(dict(web_rid='100001', anchor_id='9', nickname='测试', url='https://live.douyin.com/100001'))
        self.since = self.db.open_session(self.streamer, '8')

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def gift(self, key=1, quantity=1, price=100, sender=2, name='跑车', room='8', combo=False):
        gift = GiftStruct(id=10, name=name, type=1 if combo else 4, combo=combo)
        if price is not None:
            gift.diamond_count = price
        message = GiftMessage(common=Common(room_id=int(room), create_time=int(time.time())+1, msg_id=key),
                              gift=gift, gift_id=10, user=User(id=sender, nick_name='测试用户', pay_grade=PayGrade(level=32)),
                              to_user=User(id=9), total_count=quantity, repeat_count=quantity, group_id=42 if combo else key)
        return self.db.gift(self.streamer, room, message, key, self.since, '9')

    def test_search_scopes_align_items_totals_and_donors(self):
        self.gift(1, quantity=2, name='跑车', sender=21)
        self.gift(2, quantity=5, name='玫瑰', sender=22)
        self.gift(3, quantity=8, name='玫瑰花束', sender=23)
        with self.db.connection as c:
            c.execute("UPDATE gifts SET sender_name='玫瑰姐姐' WHERE gift_name='跑车'")
        for mode, names, qty in [
            ('exact', {'玫瑰'}, 5), ('gift', {'玫瑰', '玫瑰花束'}, 13),
            ('sender', {'跑车'}, 2), ('either', {'玫瑰','玫瑰花束','跑车'}, 15),
        ]:
            opts = dict(search=' 玫瑰 ',search_mode=mode)
            records = self.db.gift_records(self.streamer, **opts)
            self.assertEqual({r['gift_name'] for r in records['items']}, names)
            self.assertEqual(records['summary']['quantity'], qty)
            self.assertEqual(records['summary']['senders'],len(names))
            self.assertEqual(records['summary']['known_diamonds'],qty*100)
            donors = self.db.gift_records(self.streamer, donors_only=True, **opts)['top_senders']
            self.assertEqual(donors, records['summary']['top_senders'])
            self.assertEqual(sum(r['quantity'] for r in donors),qty)
        self.assertEqual(self.db.gift_records(self.streamer,search="玫瑰")['total'],1)
        self.assertEqual(self.db.gift_records(self.streamer,search="姐 跑",search_mode="either")['total'],0)
        self.assertEqual(self.db.gift_records(self.streamer,search="%",search_mode="gift")['total'],0)
        with self.assertRaises(ValueError):
            self.db.gift_records(self.streamer,search="玫瑰",search_mode="bad")

    def test_record_captures_wealth_level_and_snapshot_diamonds(self):
        self.gift(quantity=3, price=1200)
        row = self.db.gift_records(self.streamer)['items'][0]
        self.assertEqual((row['sender_name'], row['sender_level']), ('测试用户', 32))
        self.assertEqual((row['unit_diamonds'], row['total_diamonds']), (1200, 3600))

    def test_combo_growth_not_repriced_or_double_valued(self):
        self.assertEqual(self.gift(1, 1, price=10, combo=True), 1)
        self.assertEqual(self.gift(2, 3, price=10, combo=True), 2)
        self.assertEqual(self.gift(3, 3, price=999, combo=True), 0)
        result = self.db.gift_records(self.streamer)
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['summary']['known_diamonds'], 30)
        self.assertEqual(result['items'][0]['total_diamonds'], 30)

    def test_unknown_price_stays_unknown_and_zero_price_is_valid(self):
        self.gift(1, 3, price=None)
        self.gift(2, 2, price=0)
        self.gift(3, 1, price=100)
        result = self.db.gift_records(self.streamer)
        self.assertEqual(result['summary']['quantity'], 6)
        self.assertEqual(result['summary']['known_diamonds'], 100)
        self.assertEqual(result['summary']['unpriced_quantity'], 3)
        self.assertIsNone(next(row for row in result['items'] if row['quantity'] == 3)['total_diamonds'])
        self.assertEqual(next(row for row in result['items'] if row['quantity'] == 2)['total_diamonds'], 0)

    def test_total_senders_are_deduplicated_across_gift_types(self):
        self.gift(1, sender=2, name='跑车')
        self.gift(2, sender=2, name='嘉年华')
        self.gift(3, sender=3, name='跑车')
        result = self.db.gift_totals(self.streamer, '8')
        self.assertEqual(result['senders'], 2)
        self.assertEqual(result['gift_types'], 2)
        self.assertEqual(result['top_senders'][0]['quantity'], 2)

    def test_pagination_does_not_drop_or_repeat_records_after_new_insertion(self):
        for i in range(1, 8):
            self.gift(i)
        first = self.db.gift_records(self.streamer, page=1, page_size=3)
        self.gift(100)
        second = self.db.gift_records(self.streamer, page=2, page_size=3, as_of=first['as_of'])
        third = self.db.gift_records(self.streamer, page=3, page_size=3, as_of=first['as_of'])
        keys = [row['event_key'] for page in [first, second, third] for row in page['items']]
        self.assertEqual(len(keys), 7)
        self.assertEqual(len(set(keys)), 7)
        self.assertEqual(second['total'], 7)

    def test_equal_clock_snapshot_includes_only_original_rows_and_senders(self):
        from unittest.mock import patch
        with patch("time.time", return_value=time.time()):
            empty = self.db.gift_records(self.streamer)
            for i in range(1, 8):
                self.gift(i, sender=i)
            first = self.db.gift_records(self.streamer, page_size=3)
            self.gift(100, sender=100, quantity=500)
            self.assertEqual(self.db.gift_records(self.streamer, as_of=empty["as_of"])["total"], 0)
            for order in ("asc", "desc"):
                pages = [self.db.gift_records(self.streamer, page=p, page_size=3, order=order,
                                              as_of=first["as_of"]) for p in (1, 2, 3)]
                self.assertEqual([len(p["items"]) for p in pages], [3, 3, 1])
                self.assertEqual(len({r["event_key"] for p in pages for r in p["items"]}), 7)
                self.assertEqual([p["summary"]["quantity"] for p in pages], [7, 7, 7])
            donors = self.db.gift_records(self.streamer, as_of=first["as_of"], donors_only=True)
            self.assertEqual(donors["top_senders"], first["summary"]["top_senders"])
            self.assertEqual(len(donors["top_senders"]), 5)
            self.assertEqual(self.db.gift_records(self.streamer)["summary"]["top_senders"][0]["quantity"], 500)
            self.assertEqual(self.db.gift_records(self.streamer)["summary"]["quantity"], 507)

    def test_page_cursor_http_roundtrip(self):
        from fastapi.testclient import TestClient
        from types import SimpleNamespace
        from unittest.mock import patch
        from live_monitor.app import create_app
        with tempfile.TemporaryDirectory() as directory, patch("live_monitor.app.Monitor",
                return_value=SimpleNamespace(stop=lambda: None)):
            app = create_app(directory, 18941)
            with TestClient(app, base_url="http://127.0.0.1:18941") as client, patch.object(
                    app.state, "db", self.db), patch("time.time", return_value=time.time()):
                url = f"/api/streamers/{self.streamer}"
                self.gift(1)
                result = client.get(url + "/gifts").json()
                self.assertIsInstance(result["as_of"], float)
                self.gift(2, quantity=30, sender=10)
                params = {"as_of": result["snapshot"]}
                self.assertEqual(client.get(url + "/gifts", params=params).json()["total"], 1)
                self.assertEqual(client.get(url + "/senders", params=params).json()["top_senders"][0]["quantity"], 1)
                self.assertEqual(client.get(url + "/gifts").json()["total"], 2)
                for invalid in ["nan", "1:-1", "1:9999999999999999999", "1:2:3"]:
                    self.assertEqual(client.get(url + "/gifts", params={"as_of": invalid}).status_code, 400)

    def test_seven_day_history_search_and_room_scope(self):
        self.gift(1, room='8', name='跑车')
        self.gift(2, room='18', name='嘉年华')
        cutoff = retention_cutoff()
        self.db.connection.execute("UPDATE gifts SET observed_at=? WHERE room_id='8'", (cutoff,))
        self.db.connection.commit()
        self.assertEqual(self.db.gift_records(self.streamer)['total'], 2)
        self.assertEqual(self.db.gift_records(self.streamer, room_id='8')['total'], 1)
        self.assertEqual(self.db.gift_records(self.streamer, search='嘉年华')['total'], 1)
        self.assertEqual(self.db.gift_records(self.streamer, search="%' OR 1=1 --")['total'], 0)
        day = datetime.fromtimestamp(cutoff, SHANGHAI).date().isoformat()
        self.assertEqual(self.db.gift_records(self.streamer, day=day)['total'], 1)
        self.db.connection.execute("UPDATE gifts SET observed_at=? WHERE room_id='8'", (cutoff - 1,))
        self.db.connection.commit()
        self.db.invalidate_summaries(self.streamer)
        self.assertEqual(self.db.gift_records(self.streamer)['total'], 1)
        self.db.prune()
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0], 1)

    def test_detail_recent_records_and_totals_use_current_session(self):
        self.gift(1, room='8', quantity=2)
        self.gift(2, room='18', quantity=5)
        detail = self.db.detail(self.streamer, 1, '8')
        self.assertEqual(len(detail['recent_gifts']), 1)
        self.assertEqual(detail['gift_totals']['quantity'], 2)

    def test_v01_database_additive_migration_keeps_counts_without_invented_metadata(self):
        self.db.close()
        connection = sqlite3.connect(self.temp.name + '/monitor.db')
        connection.executescript('''DROP TABLE gifts; CREATE TABLE gifts (
            event_key TEXT PRIMARY KEY,streamer_id TEXT,room_id TEXT,gift_id TEXT,gift_name TEXT,
            icon TEXT,sender_key TEXT,quantity INTEGER,observed_at REAL,updated_at REAL);''')
        connection.execute('INSERT INTO gifts VALUES(?,?,?,?,?,?,?,?,?,?)',
                           ('old', self.streamer, '8', '99', '旧记录礼物', '', 'hashed', 12, time.time(), time.time()))
        connection.commit()
        connection.close()
        self.db = Database(self.temp.name)
        result = self.db.gift_records(self.streamer)
        self.assertEqual(result['summary']['quantity'], 12)
        self.assertIsNone(result['items'][0]['sender_name'])
        self.assertIsNone(result['items'][0]['sender_level'])
        self.assertIsNone(result['items'][0]['unit_diamonds'])
        self.assertIsNone(result['items'][0]['total_diamonds'])
        self.gift(100, price=100, name='旧记录礼物')
        self.assertIsNone(next(row for row in self.db.gift_records(self.streamer)['items'] if row['event_key'] == 'old')['unit_diamonds'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
