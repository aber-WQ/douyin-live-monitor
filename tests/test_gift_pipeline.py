"""Bounded source reconciliation; light signals never invent sender or income."""
import json
import unittest
from unittest.mock import patch
from live_monitor.diagnostics import RoomDiagnostics
from live_monitor.gift_wire import LightGiftMessage,LightCommon,LightGiftInfo


class GiftPipelineTests(unittest.TestCase):
    def test_light_recipient_presence_does_not_confirm_sender_or_store_gifts(self):
        d=RoomDiagnostics();d.event('WebcastLightGiftMessage')
        payload=bytes(LightGiftMessage(common=LightCommon(room_id=123),to_user_id=76543219876,
            gift_info=LightGiftInfo(gift_id=3992),repeat_count=1))
        d.observe_light(payload,{'room_id':'123','anchor_id':'76543219876'})
        snapshot=d.snapshot();light=snapshot['gift_pipeline']['light']
        self.assertEqual((light['received'],light['parsed'],light['recipient_anchor']),(1,1,1))
        self.assertNotIn('associated_user_known',light)
        self.assertEqual(light['unverified_not_stored'],1)
        self.assertIsNone(snapshot['last_gift_message_at']);self.assertEqual(snapshot['stored_quantity'],0)
        self.assertNotIn('76543219876',json.dumps(snapshot))

    def test_diagnostic_codec_failure_is_contained_and_compact_push_has_no_pipeline(self):
        d=RoomDiagnostics()
        with patch('live_monitor.gift_wire.light_metadata',side_effect=RuntimeError('private raw body')):
            d.observe_light(b'',{})
        snapshot=d.snapshot();self.assertEqual(snapshot['gift_pipeline']['light']['diagnostic_decode_failed'],1)
        self.assertEqual(snapshot['parse_errors'],0);self.assertNotIn('private raw body',json.dumps(snapshot))
        self.assertNotIn('gift_pipeline',d.snapshot(compact=True))
        self.assertNotIn('message_pipeline',d.snapshot(compact=True))

    def test_per_gift_diagnostic_memory_is_bounded(self):
        d=RoomDiagnostics()
        for gid in range(1,1000):
            d.gift_observed('standard',{'gift_id':str(gid),'recipient':'anchor','room_matches':True,'user_known':True})
        snapshot=d.snapshot()['gift_pipeline']['standard']
        self.assertEqual(snapshot['parsed'],999)
        self.assertLessEqual(len(snapshot['by_gift']),65)
        self.assertEqual(sum(r['parsed'] for r in snapshot['by_gift'].values()),999)
