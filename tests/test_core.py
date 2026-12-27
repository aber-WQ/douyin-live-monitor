"""Regression checks for counts, retention boundaries and login classification."""
import tempfile
import json
import time
import unittest
from datetime import datetime
from unittest.mock import patch

import requests

from live_monitor.auth import AuthManager, protect
from live_monitor.database import Database, SHANGHAI, retention_cutoff
from live_monitor.sources import exact_display_value, exact_supporters, normalize_url
from live_monitor.vendor.douyin_proto import Common, GiftMessage, GiftStruct, User


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.identifier = self.db.add_streamer(dict(web_rid='123456', anchor_id='900', nickname='测试主播', url='https://live.douyin.com/123456'))
        self.since = self.db.open_session(self.identifier, '800')

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def gift(self, count=1, sender=42, group=10, msgid=1, combo=True, name='跑车', recipient=900, room=800, created=None):
        return GiftMessage(common=Common(msg_id=msgid, room_id=room, create_time=created or int(time.time()) + 1),
                           gift_id=7, user=User(id=sender), to_user=User(id=recipient),
                           gift=GiftStruct(id=7, name=name, combo=combo, type=1 if combo else 4),
                           group_id=group, repeat_count=count, total_count=count, group_count=count)

    def record(self, message, payload_id=None):
        return self.db.gift(self.identifier, '800', message, payload_id or message.common.msg_id, self.since, '900')

    def test_combo_progress_and_end_do_not_double_count(self):
        self.assertEqual(self.record(self.gift(1, msgid=1)), 1)
        self.assertEqual(self.record(self.gift(2, msgid=2)), 1)
        end = self.gift(2, msgid=3)
        end.repeat_end = 1
        self.assertEqual(self.record(end), 0)
        self.assertEqual(self.record(self.gift(1, msgid=1)), 0)
        self.assertEqual(self.record(self.gift(3, sender=43, msgid=4)), 3)
        summary = self.db.gift_summary(self.identifier, '800')[0]
        self.assertEqual((summary['quantity'], summary['senders']), (5, 2))

    def test_non_combo_and_same_id_different_names(self):
        self.record(self.gift(1, msgid=20, combo=False))
        self.record(self.gift(1, msgid=20, combo=False))
        self.record(self.gift(2, msgid=21, combo=False, name='嘉年华',group=11))
        summary = {r['gift_name']: r for r in self.db.gift_summary(self.identifier, '800')}
        self.assertEqual(summary['跑车']['quantity'], 1)
        self.assertEqual(summary['嘉年华']['quantity'], 2)

    def test_replayed_old_other_room_and_other_recipient_rejected(self):
        self.assertEqual(self.record(self.gift(created=int(self.since)-10)), 0)
        self.assertEqual(self.record(self.gift(room=801)), 0)
        self.assertEqual(self.record(self.gift(recipient=901)), 0)
        self.assertEqual(self.db.gift_summary(self.identifier, '800'), [])

    def test_sender_missing_is_not_invented(self):
        self.record(self.gift(sender=0, combo=False))
        summary = self.db.gift_summary(self.identifier, '800')[0]
        self.assertEqual((summary['senders'], summary['unknown_sender_quantity']), (0, 1))

    def test_calendar_retention_preserves_boundary_and_configuration(self):
        timestamp = datetime(2026, 11, 20, 0, 0, 1, tzinfo=SHANGHAI).timestamp()
        cutoff = datetime(2026, 11, 14, tzinfo=SHANGHAI).timestamp()
        self.assertEqual(retention_cutoff(timestamp), cutoff)
        for at in [cutoff - 1, cutoff, timestamp]:
            self.db.connection.execute('INSERT INTO snapshots(streamer_id,at,online) VALUES(?,?,1)', (self.identifier, at))
        self.db.connection.commit()
        self.db.prune(timestamp)
        self.assertEqual([r[0] for r in self.db.connection.execute('SELECT at FROM snapshots ORDER BY at')], [cutoff, timestamp])
        self.assertEqual(len(self.db.streamers()), 1)

    def test_history_uses_last_observation_instead_of_peak(self):
        start = int(time.time() // 30) * 30 - 60
        for at, online in [(start+1, 100), (start+2, 70)]:
            self.db.connection.execute('INSERT INTO snapshots(streamer_id,at,online) VALUES(?,?,?)', (self.identifier, at, online))
        self.db.connection.commit()
        self.assertEqual(self.db.detail(self.identifier, 1)['points'][0]['online'], 70)

    def test_restart_preserves_session_and_gift_dedup(self):
        gift = self.gift(2)
        self.record(gift)
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertEqual(self.db.open_session(self.identifier, '800'), self.since)
        self.assertEqual(self.record(gift), 0)

    def test_rounded_source_values_are_not_fabricated(self):
        self.assertEqual(exact_supporters('8847人助力'), 8847)
        self.assertIsNone(exact_supporters('3.3万人助力'))
        self.assertEqual(exact_display_value('当前897人气值'), 897)
        self.assertIsNone(exact_display_value('当前100万+人气值'))
        with self.assertRaises(ValueError):
            normalize_url('https://douyin.com.attacker.test/123')

    def test_auth_network_failure_is_not_expiration(self):
        manager = AuthManager(self.temp.name, lambda: None)
        manager.save([dict(name='sessionid',value='test-only',domain='.douyin.com',expires=time.time()+600)], 'test')
        with patch('live_monitor.auth.DouyinClient.session_valid', side_effect=requests.ConnectionError()):
            self.assertEqual(manager.verify()['state'], 'unknown')
        self.assertTrue(manager.credentials()[0])
        with patch('live_monitor.auth.DouyinClient.session_valid', return_value=False):
            self.assertEqual(manager.verify()['state'], 'expired')
        self.assertEqual(manager.credentials()[0], '')

    def test_saved_session_is_encrypted_and_restored(self):
        manager = AuthManager(self.temp.name, lambda: None)
        manager.save([dict(name='sessionid',value='test-private-value',domain='.douyin.com',expires=-1)], 'test')
        self.assertNotIn(b'test-private-value', manager.path.read_bytes())
        restored = AuthManager(self.temp.name, lambda: None)
        self.assertEqual(restored.state, 'checking')
        self.assertEqual(restored.credentials()[1], 'test')
        self.assertEqual(protect(protect(b'test'), decrypt=True), b'test')

    def test_new_account_profile_route_survives_restart_and_keeps_gift_records(self):
        manager=AuthManager(self.temp.name,lambda:None)
        manager.save([dict(name='sessionid',value='old',domain='.douyin.com',expires=-1)],'old-agent')
        legacy=manager.browser_profile()
        self.record(self.gift(2))
        salt=self.db.salt
        manager.save([dict(name='sessionid',value='new',domain='.douyin.com',expires=-1)],'new-agent',profile_id='a'*32)
        current=manager.browser_profile()
        self.assertNotEqual(current,legacy)
        self.assertEqual(current.parent,legacy.parent)
        restored=AuthManager(self.temp.name,lambda:None)
        self.assertEqual(restored.browser_profile(),current)
        self.assertEqual(restored.credentials()[1],'new-agent')
        self.assertEqual(self.db.gift_totals(self.identifier,'800')['quantity'],2)
        self.assertEqual(self.db.salt,salt)
        manager.save([dict(name='sessionid',value='refreshed',domain='.douyin.com',expires=-1)],'new-agent')
        self.assertEqual(manager.browser_profile(),current)

    def test_invalid_saved_profile_route_is_rejected_without_using_an_external_path(self):
        manager=AuthManager(self.temp.name,lambda:None)
        manager.path.write_bytes(protect(json.dumps({'cookie':'test','profile_id':'../../outside'}).encode()))
        restored=AuthManager(self.temp.name,lambda:None)
        self.assertEqual(restored.state,'expired')
        self.assertIsNone(restored.material)

    def test_stale_login_check_cannot_expire_a_newly_saved_account(self):
        manager=AuthManager(self.temp.name,lambda:None)
        manager.save([dict(name='sessionid',value='old',domain='.douyin.com',expires=-1)],'old')
        def save_during_request():
            manager.save([dict(name='sessionid',value='new',domain='.douyin.com',expires=-1)],'new',profile_id='b'*32)
            return False
        with patch('live_monitor.auth.DouyinClient.session_valid',side_effect=save_during_request):
            self.assertEqual(manager.verify()['state'],'valid')
        self.assertEqual(manager.credentials()[1],'new')
        self.assertTrue(manager.browser_profile().name.endswith('-'+'b'*32))


if __name__ == '__main__':
    unittest.main(verbosity=2)
