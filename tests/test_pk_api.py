import csv,io,tempfile,time,unittest
from types import SimpleNamespace
from unittest.mock import patch
from fastapi.testclient import TestClient
from live_monitor.app import create_app
from live_monitor.pk_monitor import PKMonitor


class PKAPITests(unittest.TestCase):
    def test_local_history_identity_page_export_and_independent_ws_subscriptions(self):
        def create_monitor(db):
            identifier=db.add_streamer({'web_rid':'123','anchor_id':'100','nickname':'test','avatar':'','url':'https://live.douyin.com/123'})
            row={'id':identifier,'anchor_id':'100','room_id':'200'}
            pk=PKMonitor(db);now=time.time()-30
            record={'anchor_id':'100','room_id':'200','battle_id':'300','streamer_id':identifier,'first_observed_at':now,
                    'started_at':now,'finished_at':now+10,'updated_at':now+10,'state':'finished','result':'win','own_score':'25311895',
                    'players':[{'anchor_id':'100','nickname':'test'},{'anchor_id':'101','nickname':'=badformula'}],
                    'observed_contribution_ranks':{'101':{'at':now+5,'entries':[{'rank':1,'nickname':'visitor','score':'23'}]}},
                    'contribution_ranks':{'100':{'at':now+10,'entries':[{'rank':1,'nickname':'viewer','score':'120'}]}}}
            pk.storage.save(record)
            m=SimpleNamespace(pk=pk,pk_listeners=set(),view=lambda:{'streamers':[row],'server_time':time.time()},stop=lambda:None,
                pk_detail=lambda iid:pk.snapshot(row,'200',detail=True) if iid==identifier else None)
            self.identifier=identifier;self.monitor=m;return m
        with tempfile.TemporaryDirectory() as directory,patch('live_monitor.app.Monitor',side_effect=create_monitor):
            app=create_app(directory,18941)
            with TestClient(app,base_url='http://127.0.0.1:18941') as client:
                response=client.get('/api/pk/history',params={'streamer_id':self.identifier});self.assertEqual(response.status_code,200)
                row=response.json()['items'][0];self.assertEqual(row['own_score'],'25311895')
                self.assertTrue(row['has_contribution_ranks']);self.assertNotIn('contribution_ranks',row)
                self.assertEqual(client.get('/api/pk/history?streamer_id=unknown').status_code,400)
                self.assertEqual(client.get('/api/pk/history?day=2026-02-30').status_code,400)
                one=client.get('/api/pk/round',params={'streamer_id':self.identifier,'room_id':'200','battle_id':'300'})
                self.assertEqual(one.status_code,200);self.assertEqual(one.json()['result'],'win')
                self.assertEqual(one.json()['contribution_ranks']['100']['entries'][0]['score'],'120')
                self.assertEqual(client.get('/api/pk/anchors').json()[0]['anchor_id'],'100')
                exported=client.get('/api/pk/export',params={'streamer_id':self.identifier})
                parsed=list(csv.reader(io.StringIO(exported.content.decode('utf-8-sig'))))
                self.assertEqual(parsed[1][7],'25311895');self.assertEqual(parsed[1][8],"'=badformula")
                self.assertNotIn('viewer',exported.text)
                self.assertNotIn('visitor',exported.text)
                self.assertEqual(parsed[1][-1],'过程快照、结算已下发名次')
                self.assertTrue(row['has_observed_contribution_ranks'])
                self.assertNotIn('observed_contribution_ranks',row)
                self.assertEqual(one.json()['observed_contribution_ranks']['101']['entries'][0]['score'],'23')
                with client.websocket_connect('ws://127.0.0.1:18941/ws?protocol=2',headers={'Origin':'http://127.0.0.1:18941','Host':'127.0.0.1:18941'}) as ws:
                    ws.receive_json();ws.send_json({'type':'pk_subscription','streamer_id':self.identifier})
                    update=ws.receive_json();current=update['meta']['pk_detail']['current']
                    self.assertEqual(current['battle_id'],'300');self.assertIn('100',current['contribution_ranks'])
                    ws.send_json({'type':'pk_subscription','streamer_id':None});update=ws.receive_json();self.assertIsNone(update['meta']['pk_detail'])
            self.assertFalse(self.monitor.pk_listeners)


if __name__=='__main__':unittest.main()
