"""Local subscription ingress and disconnect regression, without platform traffic."""
import tempfile,time,unittest
from types import SimpleNamespace
from unittest.mock import patch
from fastapi.testclient import TestClient
from live_monitor.app import create_app

class DetailSubscriptionTests(unittest.TestCase):
    def test_binary_and_invalid_commands_do_not_break_valid_state_frames(self):
        monitor=SimpleNamespace(view=lambda:{'streamers':[],'server_time':time.time()},stop=lambda:None,pk_listeners=set(),pk_detail=lambda _:None)
        with tempfile.TemporaryDirectory() as folder,patch('live_monitor.app.Monitor',return_value=monitor):
            app=create_app(folder,port=18941)
            with TestClient(app) as client:
                for _ in range(2):
                    with client.websocket_connect('ws://127.0.0.1:18941/ws?protocol=2',
                            headers={'Origin':'http://127.0.0.1:18941','Host':'127.0.0.1:18941'}) as ws:
                        first=ws.receive_json();self.assertEqual(first['type'],'state_full')
                        ws.send_bytes(b'\x00\xffsynthetic')
                        ws.send_text('invalid JSON')
                        ws.send_json(['not a command'])
                        ws.send_json({'type':'detail_subscription','streamer_id':'unknown','include_senders':True})
                        second=ws.receive_json()
                        self.assertEqual(second['seq'],first['seq']+1)
                        self.assertIsNone(second.get('meta',{}).get('detail'))
                        ws.send_json({'type':'detail_subscription','streamer_id':None})
