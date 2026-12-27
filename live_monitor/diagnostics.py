"""Small, bounded counters; no message bodies, user identities or credentials."""
from collections import Counter
import threading
import time
import uuid


class RoomDiagnostics:
    def __init__(self):
        self.lock = threading.RLock()
        self.since = time.time()
        self.connections = 0
        self.connected_at = self.last_packet_at = self.last_gift_at = None
        self.last_stored_gift_at = None
        self.gift_signal_times = {}
        self.recovery_requests = self.automatic_recovery_requests = 0
        self.last_recovery = None
        self.packets = self.parse_errors = self.storage_errors = self.stored_quantity = 0
        self.methods, self.ignored = Counter(), Counter()
        self.activity_epoch=uuid.uuid4().hex[:16]
        self.activity_sequence=0
        self.activity_day=None
        self.activity_scope=None
        self.activity_totals={}
        self.gift_sources={'standard':Counter(),'light':Counter()}
        self.gift_source_ids={'standard':{},'light':{}}
        self.pipeline=Counter()
        self.pipeline_timings={}

    def error_counts(self):
        with self.lock:return self.parse_errors,self.storage_errors

    def _activity_context(self,day,scope):
        if (day,scope)!=(self.activity_day,self.activity_scope):
            self.activity_day,self.activity_scope=day,scope
            self.activity_totals={}

    def stored_gift(self,quantity,gift_id,name,allocation_day,day,scope):
        """Transient display watermarks from committed deltas, never an income ledger."""
        with self.lock:
            self.count('stored_quantity',quantity)
            self._gift_stage('standard','stored_messages',gift_id)
            self._gift_stage('standard','stored_quantity',gift_id,quantity)
            self._activity_context(day,scope)
            if allocation_day!=day:return
            self.activity_sequence+=1
            key=str(gift_id)
            old=self.activity_totals.get(key)
            if old is None:
                if len(self.activity_totals)>=256:
                    self.activity_totals.pop(min(self.activity_totals,key=lambda k:self.activity_totals[k]['sequence']))
                old={'gift_id':key,'name':str(name)[:100],'quantity':0,'first_sequence':self.activity_sequence}
            self.activity_totals[key]={**old,'name':str(name)[:100],'quantity':old['quantity']+quantity,'sequence':self.activity_sequence}

    def gift_activity(self,day,scope):
        with self.lock:
            self._activity_context(day,scope)
            return {'epoch':self.activity_epoch,'day':day,'scope':scope,'sequence':self.activity_sequence,
                'totals':[dict(row) for row in self.activity_totals.values()]}

    def opened(self):
        with self.lock:
            self.connections += 1
            self.connected_at = time.time()
            if self.last_recovery and self.connections > self.last_recovery['connections_before']:
                self.last_recovery.setdefault('reconnected_at', self.connected_at)

    def packet(self):
        with self.lock:
            self.packets += 1
            self.last_packet_at = time.time()

    def event(self, method):
        with self.lock:
            key = method if method in self.methods or len(self.methods) < 64 else '_other'
            self.methods[key[:100]] += 1
            if method == 'WebcastGiftMessage':
                self.last_gift_at = time.time()
                self._recovery_observed('first_standard_gift_at', self.last_gift_at)
            elif method in {'WebcastGiftPlayEventMessage', 'WebcastLightGiftMessage'}:
                self.gift_signal_times[method] = time.time()

    def _recovery_observed(self, field, at):
        if self.last_recovery and self.last_recovery.get('reconnected_at'):
            self.last_recovery.setdefault(field, at)

    def recovery_requested(self, automatic=False):
        with self.lock:
            self.recovery_requests += 1
            self.automatic_recovery_requests += int(automatic)
            self.last_recovery = {'requested_at': time.time(), 'automatic': bool(automatic),
                'connections_before': self.connections, 'stored_quantity_before': self.stored_quantity}

    def recovery_snapshot(self):
        with self.lock:
            return {'requests': self.recovery_requests, 'automatic_requests': self.automatic_recovery_requests,
                'last_request': dict(self.last_recovery) if self.last_recovery else None}

    def count(self, field, amount=1):
        with self.lock:
            setattr(self,field,getattr(self,field)+amount)
            if field == 'stored_quantity' and amount > 0:
                self.last_stored_gift_at = time.time()
                self._recovery_observed('first_stored_gift_at', self.last_stored_gift_at)

    def reject(self, reason):
        with self.lock:
            self.ignored[reason] += 1

    def _gift_stage(self,source,stage,gift_id=None,amount=1):
        self.gift_sources[source][stage]+=amount
        if gift_id is not None:
            key=str(gift_id)
            if not key.isdigit() or len(key)>24 or key=='0':key='_missing'
            rows=self.gift_source_ids[source]
            if key not in rows and len(rows)>=64:key='_other'
            rows.setdefault(key,Counter())[stage]+=amount

    def gift_observed(self,source,metadata):
        with self.lock:
            gid=metadata['gift_id'];self._gift_stage(source,'parsed',gid)
            for key in ['room_matches','user_known','associated_user_known','counter_present','gift_id_conflict']:
                if metadata.get(key):self._gift_stage(source,key,gid)
            self._gift_stage(source,'recipient_'+metadata['recipient'],gid)

    def gift_outcome(self,stage,gift_id=None,source='standard'):
        with self.lock:self._gift_stage(source,stage,gift_id)

    def gift_pack(self, gift_id, stage, quantity):
        # A baseline is a raw first counter, not a proved loss or a payment.
        with self.lock:
            self._gift_stage('standard', stage + '_groups', gift_id)
            self._gift_stage('standard', stage + '_quantity', gift_id, quantity)

    def observe_light(self,payload,room):
        # Optional light diagnostics cannot poison gift storage/ACK. This records
        # why the signal is unverified and never turns field 5 into a sender.
        from .gift_wire import light_metadata
        try:
            info=light_metadata(payload,room)
            self.gift_observed('light',info)
            self.gift_outcome('unverified_not_stored',info['gift_id'],'light')
        except Exception:
            self.gift_outcome('diagnostic_decode_failed',source='light')

    def timing(self,key,milliseconds):
        if key not in {'gift_parse_ms','gift_store_ms','gift_settings_wait_ms'}:return
        with self.lock:
            row=self.pipeline_timings.setdefault(key,{'count':0,'total':0.,'max':0.})
            row['count']+=1;row['total']+=milliseconds;row['max']=max(row['max'],milliseconds)

    def processing_batch(self,events,payload_bytes,decode_ms,process_ms):
        with self.lock:
            self.pipeline['batches']+=1;self.pipeline['events']+=events;self.pipeline['payload_bytes']+=payload_bytes
            self.pipeline['max_batch_events']=max(self.pipeline['max_batch_events'],events)
            self.pipeline['decode_ms_total']+=decode_ms;self.pipeline['decode_ms_max']=max(self.pipeline['decode_ms_max'],decode_ms)
            self.pipeline['process_ms_total']+=process_ms;self.pipeline['process_ms_max']=max(self.pipeline['process_ms_max'],process_ms)

    def acknowledgement(self,milliseconds,succeeded):
        with self.lock:
            self.pipeline['acks_sent' if succeeded else 'ack_send_failures']+=1
            self.pipeline['ack_ms_total']+=milliseconds;self.pipeline['ack_ms_max']=max(self.pipeline['ack_ms_max'],milliseconds)

    def snapshot(self,compact=False):
        with self.lock:
            result={'since':self.since,'connections':self.connections,'connected_at':self.connected_at,
                    'last_packet_at':self.last_packet_at,'last_gift_message_at':self.last_gift_at,
                    'last_stored_gift_at':self.last_stored_gift_at,'gift_signal_times':dict(self.gift_signal_times),
                    'packets':self.packets,'methods':({'WebcastGiftMessage':self.methods['WebcastGiftMessage']} if compact else dict(self.methods)),
                    'gift_ignored':dict(self.ignored),
                    'parse_errors':self.parse_errors,'storage_errors':self.storage_errors,'stored_quantity':self.stored_quantity}
            if not compact:
                result['gift_pipeline']={source:{'received':self.methods[method],**dict(self.gift_sources[source]),
                    'by_gift':{k:dict(v) for k,v in self.gift_source_ids[source].items()}}
                    for source,method in [('standard','WebcastGiftMessage'),('light','WebcastLightGiftMessage')]}
                result['message_pipeline']={'model':'synchronous_ordered_ack_after_storage',**dict(self.pipeline),
                    'timings':{k:dict(v) for k,v in self.pipeline_timings.items()}}
            return result
