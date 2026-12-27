"""Reconnect, ownership and explicit logout regressions on isolated data."""
import base64
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from live_monitor.auth import AuthManager
from live_monitor.collector import Monitor,RoomWorker
from live_monitor.database import Database




class LogoutTests(unittest.TestCase):
    def test_inflight_session_verification_cannot_restore_a_logged_out_account(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager=AuthManager(temporary,lambda:None)
            manager.save([{'name':'sessionid','value':'synthetic-only','domain':'.douyin.com','path':'/'}],'fixture')
            entered=threading.Event();release=threading.Event()
            def verify():
                entered.set();release.wait(5);return True
            with patch('live_monitor.auth.DouyinClient.session_valid',side_effect=verify):
                thread=threading.Thread(target=manager.verify);thread.start()
                try:
                    self.assertTrue(entered.wait(5));manager.logout()
                finally:
                    release.set();thread.join(5)
            self.assertFalse(thread.is_alive());self.assertEqual(manager.state,'missing')
            self.assertIsNone(manager.material);self.assertFalse(manager.path.exists())

    def test_logout_preserves_database_and_avoids_reusing_the_authenticated_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            db=Database(temporary)
            identifier=db.add_streamer({'web_rid':'100001','anchor_id':'900','nickname':'测试主播','url':'https://live.douyin.com/100001'})
            manager=AuthManager(temporary,lambda:None)
            manager.save([{'name':'sessionid','value':'synthetic-only','domain':'.douyin.com','path':'/'}],'fixture',profile_id='a'*32)
            original=manager.browser_profile();original.mkdir(parents=True);(original/'test-marker').write_text('keep')
            salt=db.salt;manager.logout()
            self.assertFalse(manager.path.exists());self.assertFalse(manager.status()['has_saved_session'])
            self.assertEqual(manager.credentials()[0],'');self.assertNotEqual(manager.browser_profile(),original)
            self.assertTrue((original/'test-marker').exists())
            self.assertEqual(db.streamers()[0]['id'],identifier);self.assertEqual(db.salt,salt)
            restored=AuthManager(temporary,lambda:None)
            self.assertNotEqual(restored.browser_profile(),original)
            self.assertEqual(restored.state,'missing');db.close()

    def test_logout_waits_for_login_cleanup_and_does_not_restore_old_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager=AuthManager(temporary,lambda:None);finished=threading.Event()
            def pending_login():
                manager.cancel_login.wait()
                manager.save([{'name':'sessionid','value':'synthetic-only','domain':'.douyin.com','path':'/'}],'fixture')
                finished.set()
            manager.login_thread=threading.Thread(target=pending_login);manager.login_thread.start()
            manager.logout()
            self.assertTrue(finished.is_set());self.assertIsNone(manager.material)
            self.assertFalse(manager.path.exists());self.assertFalse(manager.login_thread.is_alive())

    def test_logout_does_not_pause_public_monitoring(self):
        monitor=Monitor.__new__(Monitor);sequence=[]
        monitor.browser=SimpleNamespace(pause=lambda:sequence.append('pause'),resume=lambda:sequence.append('resume'))
        monitor.auth=SimpleNamespace(logout=lambda:(sequence.append('logout') or {'state':'missing'}))
        monitor.workers={'keep':'worker'}
        self.assertEqual(monitor.logout(),{'state':'missing'})
        self.assertEqual(sequence,['logout']);self.assertEqual(monitor.workers,{'keep':'worker'})


if __name__=='__main__':unittest.main()
