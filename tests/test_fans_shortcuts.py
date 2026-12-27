"""Shortcut selectors resolve server-owned identities, never client metadata."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from live_monitor.app import create_app


class FansShortcutTests(unittest.TestCase):
    def test_monitor_and_board_shortcuts_are_deduplicated_without_remote_requests(self):
        with tempfile.TemporaryDirectory() as directory, patch('live_monitor.app.Monitor') as factory:
            monitor = factory.return_value
            monitor.view.return_value = {}
            monitor.boards = {'popularity': [{'anchor_id': '345670', 'nickname': 'verified-board', 'avatar': '', 'room_id': '800001'}]}
            with TestClient(create_app(Path(directory)), base_url='http://127.0.0.1') as client:
                db = client.app.state.db
                key = db.add_streamer({'anchor_id': '234560', 'nickname': 'verified-monitor', 'avatar': '', 'web_rid': '100001', 'url': 'https://live.douyin.com/100001'})
                headers = {'X-App-Token': client.get('/api/bootstrap').json()['token']}
                with patch('live_monitor.fans_query.FansClient') as remote:
                    payload = {'streamer_id': key}
                    self.assertEqual(client.post('/api/fans/anchors', json=payload).status_code, 403)
                    first = client.post('/api/fans/anchors', json=payload, headers=headers).json()
                    second = client.post('/api/fans/anchors', json=payload, headers=headers).json()
                    self.assertFalse(first['already_added'])
                    self.assertTrue(second['already_added'])
                    self.assertEqual(second['anchor']['nickname'], 'verified-monitor')
                    board = client.post('/api/fans/anchors', json={'board': 'popularity', 'board_anchor_id': '345670'}, headers=headers)
                    self.assertEqual(board.status_code, 200)
                    self.assertEqual(board.json()['anchor']['nickname'], 'verified-board')
                    remote.assert_not_called()
                self.assertEqual(len(db.streamers()), 1)
                self.assertFalse(db.streamers()[0]['gift_enabled'])
                self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0], 0)

    def test_unknown_or_forged_source_never_writes_frontend_identity(self):
        with tempfile.TemporaryDirectory() as directory, patch('live_monitor.app.Monitor') as factory:
            monitor = factory.return_value
            monitor.view.return_value = {}
            monitor.boards = {'top100': []}
            with TestClient(create_app(Path(directory)), base_url='http://127.0.0.1') as client:
                headers = {'X-App-Token': client.get('/api/bootstrap').json()['token']}
                with patch('live_monitor.fans_query.FansClient') as remote:
                    for payload, status in [
                        ({'streamer_id': 'missing'}, 409),
                        ({'board': 'top100', 'board_anchor_id': '234560'}, 409),
                        ({'anchor_id': '234560', 'nickname': 'forged', 'avatar': 'https://example.com'}, 422),
                        ({'streamer_id': 'missing', 'url': 'https://live.douyin.com/100001'}, 400),
                        ({'board': 'top100', 'board_anchor_id': '234560', 'board_room_id': '800001'}, 400),
                    ]:
                        self.assertEqual(client.post('/api/fans/anchors', json=payload, headers=headers).status_code, status)
                    remote.assert_not_called()
                self.assertEqual(client.get('/api/fans/anchors').json()['items'], [])

    def test_insufficient_cached_identity_uses_only_server_url_for_verification(self):
        with tempfile.TemporaryDirectory() as directory, patch('live_monitor.app.Monitor') as factory:
            factory.return_value.view.return_value = {}
            factory.return_value.boards = {'top100': [{'anchor_id': '', 'room_id': '800001', 'nickname': '', 'url': 'https://live.douyin.com/100001'}]}
            with TestClient(create_app(Path(directory)), base_url='http://127.0.0.1') as client:
                headers = {'X-App-Token': client.get('/api/bootstrap').json()['token']}
                with patch('live_monitor.fans_query.FansClient') as remote:
                    remote.return_value.get.return_value = (None, '')
                    remote.return_value.resolve_anchor.return_value = {'anchor_id': '234560', 'nickname': 'verified', 'avatar': ''}
                    response = client.post('/api/fans/anchors', json={'board': 'top100', 'board_room_id': '800001'}, headers=headers)
                    self.assertEqual(response.status_code, 200)
                    remote.return_value.resolve_anchor.assert_called_once_with('https://live.douyin.com/100001')
                    self.assertEqual(response.json()['anchor']['anchor_id'], '234560')


if __name__ == '__main__':
    unittest.main()
