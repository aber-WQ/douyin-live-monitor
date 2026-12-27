"""Bounded in-memory PK state; existing local sampling checkpoints dirty rows."""
from collections import deque
import copy
import threading
import time

from .pk_contributions import ARMIES_METHOD, ObservedContributions
from .pk_protocol import decode_pk
from .pk_storage import PKStorage
from .pk_settlement import merge_players, finish_record


def bind_room_battle(event, known, anchor):
    """Apply score-only Teamfight packets to a verified lineup in this round."""
    teams = event['room_battle_teams']
    roster = {p['anchor_id']: p['team_id'] for p in event['players']}
    if known:
        if known.get('score_basis') != 'room_battle':
            return None
        previous = {p['anchor_id']: p['team_id'] for p in known['players']}
        if not teams.keys() <= set(previous.values()):
            return None
        if any(uid in previous and previous[uid] != team for uid, team in roster.items()):
            return None
        roster = previous | roster
    elif event['requires_known_room_battle'] or set(roster.values()) != teams.keys():
        return None
    if anchor not in roster or len(set(roster.values())) != 2:
        return None
    deadline = event.get('scheduled_end') or (known or {}).get('scheduled_end')
    if event['kind'] != 'finish' and deadline is not None and event['at'] > deadline + 30:
        return None

    scores = {s['anchor_id']: dict(s) for s in event['scores']}
    winner = event['room_battle_winner']
    valid_winner = winner in roster.values()
    for uid, team in roster.items():
        reading = teams.get(team)
        extra = {'team_value': reading['value'], 'team_display': reading['display']} if reading is not None else {}
        if valid_winner:
            extra['team_rank'] = 1 if team == winner else 2
        if extra:
            score = scores.setdefault(uid, {'anchor_id': uid, 'present_fields': []})
            score.update(extra)
            score['present_fields'] = [*score['present_fields'], *extra]
    return {**event, 'scores': list(scores.values())}


class PKMonitor:
    def __init__(self,database,on_changed=None):
        self.storage=PKStorage(database);self.lock=threading.RLock();self.scopes={};self.on_changed=on_changed
        self.critical_revision=0;self.changed_revision=0
        self.parse_errors=0;self.storage_errors=0

    def _scope(self,anchor,room):
        key=(anchor,room)
        if key not in self.scopes:
            if len(self.scopes)>=512:
                oldest=next(iter(self.scopes));self._save(self.scopes[oldest],time.time());self.scopes.pop(oldest)
            current=self.storage.latest(anchor,room)
            if current and current['state']=='active':
                current.update(coverage_gap=True,state='interrupted',result='unknown')
            restored=bool(current and current['state']=='interrupted')
            self.scopes[key]={'current':current,'seen':deque(maxlen=256),'last_event_at':0.,'connection_since':None,
                              'summary':None,'summary_dirty':True,'dirty':restored,'last_saved':0.,'list_at':0.,'list':None,
                              'pending_finish_gaps': {}, 'observed': ObservedContributions()}
        return self.scopes[key]

    def consume(self,streamer,event,room,since,feed=None):
        now=time.time()
        try:
            if event.method == ARMIES_METHOD:
                key = (str(streamer['anchor_id']), str(room['room_id']))
                with self.lock:
                    scope = self.scopes.get(key)
                    current = scope and scope['current']
                    if (current and str(room['anchor_id']) == key[0]
                            and streamer['id'] == current['streamer_id'] and since == scope['connection_since']):
                        scope['observed'].stage(current, feed, event.payload, now)
                return False
            normalized=decode_pk(event,room,now)
        except (ValueError,TypeError,AttributeError,KeyError,IndexError,EOFError):
            self.parse_errors+=1;return False
        if normalized is None:return False
        try:return self.observe(streamer,room,normalized,since,now,feed)
        except Exception:
            # Optional PK persistence cannot poison the existing gift ACK/replay chain.
            self.storage_errors+=1;return False

    def statistics(self):
        with self.lock:return {'scopes':len(self.scopes),'changes':self.changed_revision,'critical_changes':self.critical_revision,
                               'parse_errors':self.parse_errors,'storage_errors':self.storage_errors}

    def observe(self,streamer,room,event,since,now=None,feed=None):
        now=time.time() if now is None else now;anchor=str(streamer['anchor_id']);room_id=str(room['room_id'])
        if anchor!=str(room['anchor_id']) or anchor in {'','0'}:return False
        critical=False
        with self.lock:
            scope=self._scope(anchor,room_id);current=scope['current']
            same_round = current if current and current['battle_id'] == event['battle_id'] else None
            previous = (self.storage.get(anchor, room_id, event['battle_id'])
                        if current and not same_round and event['kind'] == 'finish' else None)
            known = same_round or previous
            room_battle = 'room_battle_teams' in event
            if room_battle:
                event = bind_room_battle(event, known, anchor)
                if event is None:
                    return False
            elif known and known.get('score_basis') == 'room_battle':
                return False
            incoming_ids={p['anchor_id'] for p in event['players']}|{s['anchor_id'] for s in event['scores']}
            if not room_battle and anchor not in incoming_ids:
                if event['kind'] != 'finish':
                    return False
                finish_ids = incoming_ids | set(event.get('contribution_ranks', {}))
                if not known or not finish_ids.intersection(p['anchor_id'] for p in known['players']):
                    return False
            identity=(event['battle_id'],event['kind'],event['event_id'])
            if identity in scope['seen']:return False
            if event['kind']=='finish' and event['at'] < ((known or {}).get('started_at') or 0):
                return False
            # Only a new, accepted live event on a newer connection supersedes
            # another room. Late settlement is confined to its own room.
            if event['kind']!='finish':
                if same_round and current['state']=='finished':return False
                if current and not same_round and (event.get('started_at') or event['at'])<(current.get('started_at') or current['first_observed_at']):return False
                if event['kind']=='score' and event['at']<scope['last_event_at']:return False
                if same_round and (scope['connection_since'] or 0)>(since or 0):return False
                others=[s for k,s in self.scopes.items() if k[0]==anchor and k[1]!=room_id and s['current'] and s['current']['state']=='active']
                if any((s['connection_since'] or 0)>=(since or 0) or s['last_event_at']>event['at'] for s in others):
                    return False
                for old in others:
                    old['current'].update(state='interrupted',result='unknown',coverage_gap=True,updated_at=now)
                    old.update(dirty=True,summary_dirty=True,list_at=0.)
                    self._save(old,now)
                    critical=True
            scope['seen'].append(identity)
            if current and current['battle_id']!=event['battle_id']:
                # A delayed old battle cannot replace the newer visible round.
                current_start=current.get('started_at') or current['first_observed_at']
                incoming=event.get('started_at') or event['at']
                if previous is not None or incoming<current_start:
                    if event['kind']!='finish':return False
                    if previous is None:return False
                    before_previous=copy.deepcopy(previous)
                    merge_players(previous,event,streamer)
                    finish_record(previous, event, scope['pending_finish_gaps'])
                    if previous==before_previous:return False
                    previous['updated_at']=now
                    self.storage.save(previous);scope['summary_dirty']=True;scope['list_at']=0.
                    self.critical_revision+=1
                    if self.on_changed:self.on_changed(True)
                    return True
                if current['state']=='active':
                    current.update(state='interrupted',coverage_gap=True,result='unknown',updated_at=now)
                    self.storage.save(current)
                current=None
            if current is None:
                current={'anchor_id':anchor,'room_id':room_id,'battle_id':event['battle_id'],'streamer_id':streamer['id'],
                         'first_observed_at':now,'started_at':event.get('started_at'),'scheduled_end':event.get('scheduled_end'),
                         'finished_at':None,'updated_at':now,'state':'active','result':'unknown','own_score':None,
                         'players':[],'mode':event.get('mode'),'play_mode':event.get('play_mode'),'team_mode':event.get('team_mode'),
                         'start_observed':False,'finish_observed':False,'coverage_gap':False,
                         'score_basis':'room_battle' if room_battle else 'individual','source_method':event.get('source_method')}
                # A handoff between rounds is not a gap inside the new round.
                scope.update(current=current,last_event_at=0.,connection_since=None,
                             summary_dirty=True,observed=ObservedContributions(scope.get('current')))
                critical=True
            late_start=event['kind']=='start' and event['at']<scope['last_event_at']
            if event['at']<scope['last_event_at'] and event['kind'] not in {'finish','start'}:return False
            if current['state']=='finished' and event['kind']!='finish':return False
            # Observed rankings are replaced as a unit, never mutated in place.
            observed = current.get('observed_contribution_ranks')
            before=copy.deepcopy(current, {id(observed): observed} if observed else None)
            same_connection=since==scope['connection_since']
            if scope['connection_since'] is not None and not same_connection:
                current['coverage_gap']=True
            scope['connection_since']=max(since or 0,scope['connection_since'] or 0);scope['last_event_at']=max(scope['last_event_at'],event['at'])
            for key in ['started_at','scheduled_end','mode','play_mode','team_mode']:
                if event.get(key) is not None and ((not late_start and current['state']!='finished') or current.get(key) is None):current[key]=event[key]
            if room_battle and late_start:
                # A delayed start can complete the lineup and timing, but its
                # initial scores have no newer version than the live reading.
                event = {**event, 'scores': []}
            merge_players(current,event,streamer,same_connection=same_connection)
            if event['kind']=='start':
                start=current.get('started_at')
                offset=(current['platform_clock_at']-current['observed_clock_at']) if late_start else event['at']-now
                local_start=start-offset if start else None
                current['start_observed']=bool(start and since<=local_start+5 and event['at']-start<=60)
                if current['state']=='interrupted':current['coverage_gap']=True
                current['state']='active';critical=critical or not before.get('start_observed')
            elif event['kind']=='score':
                if current['state']=='interrupted':current['coverage_gap']=True
                current['state']='active'
            elif event['kind']=='finish':
                # Only a changed terminal payload is a new boundary, not replay IDs.
                finish_record(current, event, scope['pending_finish_gaps'])
                critical=current!=before
            observed = scope['observed']
            prior_preview = observed.preview
            observed.bracket(current, feed, event, incoming_ids, scope['last_event_at'])
            if current==before and not critical:
                if observed.preview is prior_preview:return False
                # A bracketed room preview changes only the private detail.
                self.changed_revision+=1
                if self.on_changed:self.on_changed(False)
                return True
            current['updated_at']=now
            if not late_start and event['at']>=current.get('platform_clock_at',0):current.update(platform_clock_at=event['at'],observed_clock_at=now)
            scope['dirty']=True
            if critical:scope['summary_dirty']=True
            self.changed_revision+=1
            if critical:
                self.critical_revision+=1;scope['list_at']=0.;self._save(scope,now)
        if self.on_changed:self.on_changed(critical)
        return True

    def _save(self,scope,now):
        if scope['current'] and scope['dirty']:
            self.storage.save(scope['current']);scope.update(dirty=False,last_saved=now)

    def flush(self,now=None):
        now=time.time() if now is None else now
        expired=False
        with self.lock:
            for scope in self.scopes.values():
                current=scope['current']
                if current and current['state']=='active' and current.get('scheduled_end') and current.get('platform_clock_at'):
                    clock=current['platform_clock_at']+max(0,now-current['observed_clock_at'])
                    if clock>current['scheduled_end']+30:
                        current.update(state='interrupted',result='unknown',coverage_gap=True,updated_at=now)
                        scope.update(dirty=True,summary_dirty=True,list_at=0.);self._save(scope,now);expired=True
                if now-scope['last_saved']>=30:self._save(scope,now)
            if expired:self.critical_revision+=1
        if expired and self.on_changed:self.on_changed(True)

    def interrupt(self,identifier=None):
        now=time.time()
        changed=False
        with self.lock:
            for scope in self.scopes.values():
                current=scope['current']
                if current and current['state']=='active' and (identifier is None or current['streamer_id']==identifier):
                    current.update(state='interrupted',result='unknown',coverage_gap=True,updated_at=now)
                    scope.update(dirty=True,summary_dirty=True,list_at=0.);self._save(scope,now)
                    changed=True
            if changed:self.critical_revision+=1
        if changed and self.on_changed:self.on_changed(True)

    def last_observation(self, anchor_id, room_id):
        with self.lock:
            scope=self.scopes.get((str(anchor_id),str(room_id)))
            return (scope.get('last_event_at') or None) if scope else None

    def audience_observation(self, anchor_id, room_id):
        with self.lock:
            scope=self.scopes.get((str(anchor_id),str(room_id)))
            current=scope.get('current') if scope else None
            at=scope.get('last_event_at') if scope else None
            if current and at and current['state'] in {'active','finished'}:
                return current['battle_id'],at,current['state']
        return None

    def snapshot(self,streamer,room_id,*,detail=False):
        if not room_id or str(streamer.get('anchor_id','')) in {'','0'}:return {'current':None,'summary':None}
        with self.lock:
            scope=self._scope(str(streamer['anchor_id']),str(room_id));now=time.monotonic()
            if not detail and scope['list'] is not None and now-scope['list_at']<2:return scope['list']
            # Score frames never invalidate session aggregation. Only persisted round state does.
            if scope['summary_dirty'] and not scope['dirty']:
                scope['summary']=self.storage.session_summary(str(streamer['anchor_id']),str(room_id));scope['summary_dirty']=False
            current = scope['current']
            if detail and current and current['state']=='active':
                observed = scope['observed']
                current = {**current, 'process_rank_status': observed.status}
                if observed.preview:
                    current['segment_contribution_ranks'] = observed.preview
            if not detail and current:
                current = {key: value for key, value in current.items()
                           if key not in {'contribution_ranks', 'observed_contribution_ranks'}}
            value={'streamer_id':streamer['id'],'current':copy.deepcopy(current),'summary':copy.deepcopy(scope['summary']),
                   'history_revision':self.critical_revision,'stats_basis':'本场已观测PK；累计/最高/平均为已确认个人原生积分，队伍总分不混加'}
            if not detail:scope.update(list=value,list_at=now)
            return value
