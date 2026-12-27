"""Independent query references and local data-flow regression coverage."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import asyncio
import time

from live_monitor.database import Database
from live_monitor.fans_query import FansQueries, FansQueryError
from live_monitor.gift_identity import resolve_event

ANCHOR={'anchor_id':'234560', 'nickname':'独立查询主播', 'avatar':''}


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.db=Database(self.temp.name)
        self.service=FansQueries(self.db)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def add(self):
        with patch('live_monitor.fans_query.FansClient') as factory:
            factory.return_value.get.return_value=(None, '')
            factory.return_value.resolve_anchor.return_value=dict(ANCHOR)
            return self.service.add_reference('synthetic_handle')

    def test_add_deduplicates_and_persists_without_monitor_enrollment(self):
        first=self.add();second=self.add()
        self.assertFalse(first['already_added']);self.assertTrue(second['already_added'])
        self.assertEqual(self.service.references(),[ANCHOR]);self.assertEqual(self.db.streamers(),[])
        self.db.close();self.db=Database(self.temp.name);self.service=FansQueries(self.db)
        self.assertEqual(self.service.references(),[ANCHOR])
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],0)

    def test_reference_query_survives_removing_monitor_and_removal_leaves_statistics(self):
        identifier=self.db.add_streamer(dict(web_rid='100001',url='https://live.douyin.com/100001',**ANCHOR))
        self.db.set_enabled(identifier,False)
        self.add();self.db.remove_streamer(identifier)
        with patch('live_monitor.fans_query.FansClient') as factory:
            factory.return_value.query.return_value={'used_login_session':False}
            self.assertFalse(self.service.query('target',[],reference_ids=['234560'])['used_login_session'])
            self.assertEqual(factory.return_value.query.call_args.args[1],[ANCHOR])
        before=[tuple(r) for r in self.db.connection.execute('SELECT * FROM streamers')]
        self.service.remove_reference('234560')
        self.assertEqual(self.service.references(),[])
        self.assertEqual(before,[tuple(r) for r in self.db.connection.execute('SELECT * FROM streamers')])

    def test_missing_reference_rejects_without_network_and_bad_settings_are_not_overwritten(self):
        with patch('live_monitor.fans_query.FansClient') as factory:
            with self.assertRaises(FansQueryError) as error:
                self.service.query('x',[],reference_ids=['234560'])
            self.assertEqual(error.exception.code,'anchor_changed');factory.assert_not_called()
        self.db.set_setting('fans_query_anchors',{'unexpected':'shape'})
        with self.assertRaises(FansQueryError):self.service.remove_reference('234560')
        self.assertEqual(self.db.setting('fans_query_anchors'),{'unexpected':'shape'})

    def test_api_independent_crud_uses_token_and_queries_saved_identity(self):
        from fastapi.testclient import TestClient
        from live_monitor.app import create_app
        # The current DB is closed before another instance opens this directory.
        self.db.close()
        try:
            with patch('live_monitor.app.Monitor') as monitor:
                monitor.return_value.view.return_value={'streamers':[]}
                with TestClient(create_app(Path(self.temp.name)),base_url='http://127.0.0.1') as client:
                    self.assertEqual(client.get('/api/fans/anchors').json()['items'],[])
                    self.assertEqual(client.post('/api/fans/anchors',json={'url':'x'}).status_code,403)
                    headers={'X-App-Token':client.get('/api/bootstrap').json()['token']}
                    with patch('live_monitor.fans_query.FansClient') as factory:
                        factory.return_value.get.return_value=(None,'')
                        factory.return_value.resolve_anchor.return_value=dict(ANCHOR)
                        response=client.post('/api/fans/anchors',json={'url':'x'},headers=headers)
                        self.assertEqual(response.status_code,200)
                        factory.return_value.query.return_value={'used_login_session':False}
                        response=client.post('/api/fans/query',json={'target':'x','reference_ids':['234560']},headers=headers)
                        self.assertEqual(response.status_code,200)
                        self.assertEqual(factory.return_value.query.call_args.args[1],[ANCHOR])
                    self.assertEqual(client.delete('/api/fans/anchors/234560').status_code,403)
                    self.assertEqual(client.delete('/api/fans/anchors/234560',headers=headers).json()['items'],[])
        finally:
            self.db=Database(self.temp.name)


class GiftLookupTests(unittest.TestCase):
    def test_unresolved_recipient_alias_uses_index_and_keeps_original_event_key(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(directory)
            try:
                with db.connection:
                    db.connection.execute('''INSERT INTO gifts(event_key,streamer_id,room_id,gift_id,gift_name,sender_key,
                      quantity,raw_group_id,observed_at,updated_at) VALUES('old-message','x','800','7','合成','sender',99,'55',1,1)''')
                    db.connection.execute("INSERT INTO gift_event_links VALUES('g:800:7:sender:0:55','old-message')")
                traces=[];db.connection.set_trace_callback(traces.append)
                key,previous,_=resolve_event(db.connection,'800','7','sender','900',55,['new-message'])
                db.connection.set_trace_callback(None)
                self.assertEqual((key,previous['quantity'],previous['recipient_id']),('old-message',99,None))
                sql=next(q for q in traces if 'SELECT event_key FROM gifts WHERE event_key IN' in q)
                plans=[r[3] for r in db.connection.execute('EXPLAIN QUERY PLAN '+sql)]
                self.assertTrue(any('SEARCH gifts' in p for p in plans),plans)
                self.assertFalse(any('SCAN' in p for p in plans),plans)
                self.assertEqual(db.connection.execute('SELECT quantity FROM gifts').fetchone()[0],99)
            finally:db.close()


class ShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_reset_page_transport_cannot_prevent_lifespan_cleanup(self):
        import main
        import uvicorn
        from unittest.mock import AsyncMock
        configs=[]
        app=SimpleNamespace(state=SimpleNamespace())
        server_type=uvicorn.Server
        def factory(config):
            configs.append(config)
            return SimpleNamespace(run=lambda:None)
        with patch.object(main,'available_port',return_value=18929),patch.object(main,'create_app',return_value=app),\
                patch.object(main,'write_json'),patch.object(main.uvicorn,'Server',side_effect=factory):
            main.serve(SimpleNamespace(port=18929,no_browser=True))
        server=server_type(configs[0]);server.force_exit=False
        closed=asyncio.Event()
        class ResetTransport:
            was_closed=False
            def close(self):self.was_closed=True
            async def wait_closed(self):
                closed.set()
                await asyncio.Event().wait()
        transport=ResetTransport();server.servers=[transport]
        server.lifespan=SimpleNamespace(shutdown=AsyncMock())
        started=time.monotonic()
        await asyncio.wait_for(server.shutdown(),15)
        self.assertTrue(transport.was_closed and closed.is_set())
        server.lifespan.shutdown.assert_awaited_once()
        self.assertLess(time.monotonic()-started,15)

    def test_concurrent_page_reads_share_one_snapshot_and_cache_from_completion(self):
        from live_monitor.collector import Monitor
        with tempfile.TemporaryDirectory() as directory:
            db=Database(directory)
            try:
                identifier=db.add_streamer(dict(web_rid='100001',url='https://live.douyin.com/100001',**ANCHOR))
                db.set_enabled(identifier,False)
                m=Monitor.__new__(Monitor);m.db=db;m.lock=threading.RLock();m.cache=None;m.cache_at=0
                m.boards={};m.last_cleanup=None;m.auth=SimpleNamespace(status=lambda:{})
                m._collection_control=MagicMock();m._collection_control.gift_status.return_value=('disabled','礼物关闭');m._collection_control.snapshot.return_value={}
                entered=threading.Event();release=threading.Event()
                def view(gift_view):entered.set();self.assertTrue(release.wait(3));return {'id':identifier,**gift_view}
                worker=MagicMock();worker.view.side_effect=view;m.workers={identifier:worker}
                with ThreadPoolExecutor(max_workers=3) as pool:
                    first=pool.submit(m.view);self.assertTrue(entered.wait(1))
                    others=[pool.submit(m.view) for _ in range(2)]
                    release.set();values=[first.result(3),*[f.result(3) for f in others]]
                self.assertEqual(worker.view.call_count,1)
                self.assertTrue(all(v is values[0] for v in values))
                self.assertGreaterEqual(m.cache_at,values[0]['server_time'])
            finally:db.close()
