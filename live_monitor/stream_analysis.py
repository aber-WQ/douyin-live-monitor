"""Read-only analysis of one verified anchor and room."""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
import json
import math
from statistics import median
import time

from .audience import MAX_SAMPLE_GAP, window_change
from .identities import report_streamers
from .read_model import read_query
from .reporting import day_key

ACTIVITY = {
    'chat_count': 'monitor_seconds', 'entry_count': 'monitor_seconds', 'like_delta': 'like_seconds',
    'follow_events': 'monitor_seconds', 'share_events': 'monitor_seconds',
    'club_joins': 'monitor_seconds', 'club_upgrades': 'monitor_seconds',
    'gift_quantity': 'gift_monitor_seconds', 'known_diamonds': 'gift_monitor_seconds',
}
RANKS = ('popularity', 'supporters')
LEVELS = (100, 500, 1000, 5000, 10000)
PHASE_WINDOW = 300
MAX_INTERVALS = 12000


def _present_total(rows, key):
    values = [row[key] for row in rows if row.get(key) is not None]
    return sum(values) if values else None


def _contained(rows, ranges):
    return [row for row in rows if any(start <= row['minute'] and row['minute'] + row['interval_seconds'] <= end
                                      for start, end in ranges)]


def _inside(at, ranges):
    return any(start <= at < end for start, end in ranges)


def _online_points(raw, intervals, start, end=math.inf):
    first_raw = raw[0]['at'] if raw else math.inf
    resets = sorted({row['continuous_from'] for row in intervals if row['continuous_from'] is not None and row['continuous_from'] < end})
    archived = [{'at': row['at'], 'online': row['online'], 'grain': row['interval_seconds'],
                 'run': row['continuous_from']} for row in intervals
                if row['at'] is not None and start <= row['at'] < min(first_raw,end)]
    points = sorted(archived, key=lambda point: point['at'])
    points.extend({'at': row['at'], 'online': row['online'], 'grain': 10, 'gap': bool(row['gap_online'])} for row in raw if start <= row['at'] < end)
    previous = None
    for point in points:
        before = previous
        previous = point
        if not before or point['online'] is None or before['online'] is None:
            point['break'] = True
        elif point['grain'] == before['grain'] == 10:
            index = bisect_right(resets, before['at'])
            reset = index < len(resets) and resets[index] <= point['at']
            point['break'] = point['at'] - before['at'] > MAX_SAMPLE_GAP or point['gap'] or reset
        else:
            run = point.get('run')
            point['break'] = (point['grain'] != before['grain'] or run is None or run != before.get('run')
                              or point['at'] - before['at'] > 2 * point['grain'])
    return points


def _online_edges(points):
    for previous, point in zip(points, points[1:]):
        if not point['break'] and point['grain'] == previous['grain'] == 10 and point['at'] > previous['at']:
            yield previous['at'], point['at'], previous['online'], point['online']


def _online_window_changes(points):
    continuous = []
    for point in points:
        if point['break']:
            continuous.clear()
        if point['online'] is not None:
            continuous.append((point['at'], point['online']))
    changes = {}
    for minutes in (1, 5, 15):
        if not continuous or minutes * 60 < points[-1]['grain']:
            continue
        result = window_change(continuous, minutes * 60)
        if result:
            delta, base, seconds = result
            changes[str(minutes)] = {'delta': delta, 'percent': 100 * delta / base if base else None,
                                     'seconds': seconds, 'at': continuous[-1][0]}
    return changes


def _online_movements(edges):
    speeds = [abs(end-before) / (right-left) for left, right, before, end in edges]
    floor = max(2, min(median(speeds) * 2.5, 30)) if speeds else 2
    moves = []
    for start, end, before, after in edges:
        delta = after - before
        if abs(delta) / (end-start) < floor:
            continue
        if moves and moves[-1]['end'] == start and (moves[-1]['delta'] > 0) == (delta > 0):
            moves[-1].update(end=end, after=after, delta=after-moves[-1]['before'])
        else:
            moves.append({'start': start, 'end': end, 'before': before, 'after': after, 'delta': delta})
    return [{**move, 'seconds': move['end'] - move['start']} for move in moves
            if abs(move['delta']) >= max(20, move['before'] * .05)]


def _rank_comparison(rows, key, ranges):
    delta = None
    coverage = 0.
    previous = None
    for row in rows:
        at, value = row[key+'_at'], row[key]
        if at is None or value is None or not _inside(at, ranges):
            previous = None
            continue
        if previous:
            before, old, minute, grain = previous
            gap = at-before
            if (minute+grain==row['minute'] and 0 < gap <= 2 * max(grain, row['interval_seconds'])
                    and int(before//3600) == int(at//3600)
                    and any(start <= before < at < end for start,end in ranges)):
                delta = (delta or 0) + value - old
                coverage += gap
        previous = at, value, row['minute'], row['interval_seconds']
    return {'delta': delta, 'seconds': coverage}


def _summary(ranges, intervals, points, edges, verified_peak=None, metric_keys=ACTIVITY):
    full = _contained(intervals, ranges)
    full_ids = {id(row) for row in full}
    observed = [p for p in points if _inside(p['at'], ranges) and p['online'] is not None]
    covered = sum(row['seconds'] for row in full)
    weight = sum(row['weighted'] for row in full)
    basis = 'intervals'
    if not covered:
        basis = 'samples'
        for left, right, previous, _ in edges:
            seconds = sum(max(0, min(right, end) - max(left, start)) for start, end in ranges)
            covered += seconds
            weight += seconds * previous
    candidates = [(p['online'], p['at'], None) for p in observed]
    candidates.extend((row['online_peak'], None, [row['minute'], row['minute']+row['interval_seconds']])
                      for row in full if row['online_peak'] is not None)
    if verified_peak and _inside(verified_peak[1], ranges):
        candidates.append((*verified_peak, None))
    peak, peak_at, peak_window = max(candidates, key=lambda p: (p[0], p[1] is not None, -(p[1] or 0)),
                                      default=(None, None, None))
    changes = [_online_window_changes([p for p in points if start <= p['at'] < end]) for start,end in ranges]
    # Compare a stage's first and last actual readings within the same known run.
    net = None
    if len(ranges) == 1 and len(observed) >= 2 and all(not p['break'] for p in observed[1:]):
        net = observed[-1]['online'] - observed[0]['online']
    activity = {}
    for key in metric_keys:
        values = [row for row in full if row[key] is not None]
        seconds = sum(min(row.get(ACTIVITY[key]) or 0, row['interval_seconds']) for row in values)
        counted = sum(row[key] for row in values) if values else None
        rate_count = sum(row[key] for row in values if row.get(ACTIVITY[key]))
        # A five-minute archive can show its observed total. Comparing it
        # as a one-minute peak would invent the distribution within the bin.
        peaks = [row for row in values if row['interval_seconds'] == 60]
        high = max(peaks, key=lambda row: row[key], default=None)
        activity[key] = {'count': counted, 'seconds': seconds, 'rate': rate_count*60/seconds if seconds else None,
                         'peak': {'count': high[key], 'start': high['minute'], 'end': high['minute']+60} if high else None}
    return {'duration': sum(end-start for start,end in ranges), 'online_seconds': covered,
            'online_average': weight/covered if covered else None, 'online_basis': basis,
            'peak': peak, 'peak_at': peak_at, 'peak_window': peak_window, 'online_delta': net,
            'online_latest': [observed[-1]['at'],observed[-1]['online']] if observed else None,
            'changes': changes[-1] if changes else {}, 'activity': activity,
            'ranks': {key: _rank_comparison(intervals,key,ranges) for key in RANKS},
            'monitor_seconds': _present_total(full,'monitor_seconds'),
            'gift_monitor_seconds': _present_total(full,'gift_monitor_seconds'),
            'partial_buckets': sum(1 for row in intervals if id(row) not in full_ids and any(
                row['minute'] < end and row['minute']+row['interval_seconds'] > start for start,end in ranges))}


def _subtract(start, end, cuts):
    if start >= end:
        return []
    result = []
    for left,right in sorted(cuts):
        if right <= left or right <= start or left >= end:
            continue
        if start < left:
            result.append((start,left))
        start = max(start,right)
    if start < end:
        result.append((start,end))
    return result


class StreamAnalysis:
    @read_query
    def analysis_anchors(self):
        return [{key: row[key] for key in ('id','anchor_id','nickname','removed')}
                for row in report_streamers(self.connection) if row['anchor_id'] not in ('','0')]

    def _scene_context(self, identifier):
        row = self.connection.execute("SELECT id,anchor_id,nickname,gift_scope FROM streamers WHERE id=?", (identifier,)).fetchone()
        if not row or row['anchor_id'] in ('','0'):
            raise ValueError('找不到已核实主播')
        return row

    @read_query
    def analysis_sessions(self, identifier, before=None, before_room=None):
        streamer = self._scene_context(identifier)
        where,args = self._identity_filter(identifier)
        rows = [dict(row) for row in self.connection.execute(f'''SELECT * FROM (
            SELECT room_id,first_seen,last_live_at,detected_end_at FROM audience_sessions WHERE anchor_id=?
            UNION ALL
            SELECT room_id,monitor_started_at,last_seen,ended_at FROM sessions s WHERE {where}
            AND NOT EXISTS (SELECT 1 FROM audience_sessions a WHERE a.anchor_id=? AND a.room_id=s.room_id))
            WHERE (first_seen,room_id)<(?,?)
            ORDER BY first_seen DESC,room_id DESC LIMIT 51''',
            (streamer['anchor_id'],*args,streamer['anchor_id'], before if before is not None else time.time()+1, before_room or ''))]
        return {'items': rows[:50], 'next': [rows[49]['first_seen'],rows[49]['room_id']] if len(rows)>50 else None}

    def _analysis_buckets(self, anchor, room, start, end):
        rows = self._audience_intervals(anchor, room, int(start//300)*300, end, MAX_INTERVALS+1)
        if len(rows)>MAX_INTERVALS:
            raise ValueError('此场次太长，请先指定更短的分析范围')
        minutes = {row['minute']//300 for row in rows if row['interval_seconds']==60}
        # A migrated or older backup might retain overlapping bins.
        rows = [row for row in rows if row['minute']+row['interval_seconds']>start
                and (row['interval_seconds']==60 or row['minute']//300 not in minutes)]
        return list(reversed(rows))

    def _analysis_pk(self, anchor, room, start, end, battle):
        entries = self.connection.execute('''SELECT battle_id,opponents,started_at,finished_at,state,
            result,sort_at,updated_at,content FROM pk_rounds WHERE anchor_id=? AND room_id=?
            AND sort_at<? AND MAX(COALESCE(finished_at,0),updated_at)>=? ORDER BY sort_at,battle_id''',
            (anchor,room,end+PHASE_WINDOW,start-PHASE_WINDOW))
        result = []
        for row in entries:
            record = json.loads(row['content'])
            result.append({key:row[key] for key in ('battle_id','opponents','state','result')} | {
                'start':row['started_at'] if record.get('start_observed') else None,
                'end':row['finished_at'] if record.get('finish_observed') else None,
                'observed_from':record.get('first_observed_at') or row['sort_at'], 'observed_to':row['updated_at'],
                'coverage_gap':bool(record.get('coverage_gap'))})
        return result,next((item for item in result if item['battle_id']==battle),None)

    def _analysis_tickets(self, identifier, room, start, end, now):
        from .database import retention_cutoff
        since = max(start, retention_cutoff(now))
        if since>=end:
            return {'from':since,'through':end,'available':False}
        identity, identifiers = self._identity_filter(identifier)
        scope, scope_args = self._scope_filter(identifier)
        where = identity + " AND room_id=? AND quantity>0 AND observed_at>=? AND observed_at<?" + scope
        args = [*identifiers,room,since,end,*scope_args]
        # Retained combo rows expose insertion and last increase only. A group
        # straddling the range boundary must not contribute its entire total.
        crossing = self.connection.execute(f"""SELECT COUNT(*) FROM gifts WHERE {identity}
            AND room_id=? AND quantity>0 AND ((observed_at>=? AND observed_at<? AND updated_at>=?)
            OR (observed_at>=? AND observed_at<? AND updated_at>=?)) {scope}""",
            [*identifiers,room,since,end,end,retention_cutoff(now),since,since,*scope_args]).fetchone()[0]
        counts = self.connection.execute(f"""SELECT COUNT(*) records,
            COUNT(DISTINCT CASE WHEN gift_name='人气票' THEN sender_key END) senders,
            SUM(CASE WHEN gift_name='人气票' THEN quantity END) tickets,
            SUM(CASE WHEN gift_name='人气票' AND sender_key IS NULL THEN quantity END) unidentified,
            SUM(CASE WHEN gift_name='人气票' AND updated_at>observed_at THEN quantity END) unlocated,
            MAX(accounting_version<2) legacy, SUM(CASE WHEN sender_key IS NULL THEN quantity*unit_diamonds END) unknown_diamonds,
            SUM(CASE WHEN unit_diamonds IS NULL THEN quantity END) unpriced FROM gifts WHERE {where} AND updated_at<?""",
            [*args,end]).fetchone()
        points = defaultdict(dict)
        if counts['tickets'] is not None:
            for at, count in self.connection.execute(f"""SELECT CAST(first_at/60 AS INTEGER)*60,COUNT(*) FROM
                (SELECT MIN(observed_at) first_at FROM gifts WHERE {where} AND updated_at<? AND gift_name='人气票'
                AND sender_key IS NOT NULL GROUP BY sender_key) GROUP BY 1 ORDER BY 1""",[*args,end]):
                points[at]['new_senders'] = count
            for at, quantity in self.connection.execute(f"""SELECT CAST(observed_at/60 AS INTEGER)*60,SUM(quantity)
                FROM gifts WHERE {where} AND updated_at=observed_at AND gift_name='人气票' GROUP BY 1 ORDER BY 1""",args):
                points[at]['located_tickets'] = quantity
        amounts = [r[0] for r in self.connection.execute(f"""WITH people AS (
            SELECT SUM(quantity*unit_diamonds) amount FROM gifts WHERE {where} AND updated_at<? AND sender_key IS NOT NULL
            AND unit_diamonds IS NOT NULL GROUP BY sender_key HAVING SUM(quantity*unit_diamonds)>0
        ) SELECT amount FROM people ORDER BY amount DESC LIMIT 10""",[*args,end])]
        total = self.connection.execute(f"""SELECT SUM(quantity*unit_diamonds) FROM gifts WHERE {where} AND updated_at<?
            AND sender_key IS NOT NULL AND unit_diamonds IS NOT NULL""",[*args,end]).fetchone()[0]
        legacy = self._legacy_day(identifier)
        review = bool(counts['legacy'] or (legacy and day_key(since)<=legacy and counts['records'])
                      or self.review_info(identifier, day_key(since), (date.fromisoformat(day_key(end))+timedelta(days=1)).isoformat(),room))
        cumulative = 0
        timeline = []
        for at, point in sorted(points.items()):
            cumulative += point.get('new_senders',0)
            timeline.append({'at':at,'cumulative_senders':cumulative,**point})
        return {'from':since,'through':end,'available':True,'partial':since>start or bool(crossing),
                'crossing_groups':crossing,'review':review,**{k:counts[k] for k in (
                    'tickets','unidentified','unlocated','unknown_diamonds','unpriced')},
                'senders':counts['senders'] if counts['tickets'] is not None else None,
                'points':timeline,'concentration':{
                    'basis':total if not review else None,
                    'shares':{str(k):sum(amounts[:k])/total for k in (1,5,10)} if total and not review else {}}}

    @read_query
    def analyze_stream(self, identifier, room, start=None, end=None, battle=None, now=None):
        from .database import retention_cutoff
        now = time.time() if now is None else now
        streamer = self._scene_context(identifier)
        anchor = streamer['anchor_id']
        where,args = self._identity_filter(identifier)
        room_filter = f'{where} AND room_id=?'
        room_args = (*args,room)
        scene = self.connection.execute('SELECT * FROM audience_sessions WHERE anchor_id=? AND room_id=?',(anchor,room)).fetchone()
        if not scene:
            legacy = self.connection.execute(f'''SELECT monitor_started_at first_seen,last_seen last_live_at,
                ended_at detected_end_at FROM sessions WHERE {room_filter}''',room_args).fetchone()
            if legacy is None:
                return None
            scene = {**dict(legacy), **dict.fromkeys(('followers_first','followers_first_at','followers_end','followers_end_at'))}
        start_of_scene = scene['first_seen']
        early = self.connection.execute(f'SELECT MIN(at) FROM snapshots WHERE {room_filter} AND at>=?',
                                        (*room_args,retention_cutoff(now))).fetchone()[0]
        if early is not None:
            start_of_scene = min(start_of_scene,early)
        last_live = scene['last_live_at']
        until = min(now,scene['detected_end_at'] or (now if now-last_live<=60 else math.nextafter(last_live,math.inf)))
        left,right = max(start_of_scene,start if start is not None else start_of_scene),min(until,end if end is not None else until)
        if not math.isfinite(left) or not math.isfinite(right) or left>=right:
            raise ValueError('所选时间与场次没有重合')
        intervals = self._analysis_buckets(anchor,room,left,right)
        raw = self._snapshot_trend(room_filter,room_args,max(left,retention_cutoff(now)),right,10)
        points = _online_points(raw,intervals,left,right)
        edges = list(_online_edges(points))
        peak = self.connection.execute('''SELECT monitored_online_peak,monitored_online_peak_at FROM sessions
            WHERE room_id=? AND '''+where,(room,*args)).fetchone()
        verified_peak = tuple(peak) if peak and all(v is not None for v in peak) else None
        value = _summary([(left,right)],intervals,points,edges,verified_peak)
        levels = [0.]*(len(LEVELS)+1)
        for first,last,online,_ in edges:
            levels[bisect_right(LEVELS,online)] += max(0,min(last,right)-max(first,left))
        rounds,chosen = self._analysis_pk(anchor,room,left,right,battle)
        phases = []
        if chosen and chosen['start'] and chosen['end'] and chosen['start']<chosen['end']:
            cuts = [(r['start'] or r['observed_from'],r['end'] or r['observed_to']) for r in rounds if r is not chosen]
            a,b = chosen['start'],chosen['end']
            for key,start,end in [('before',a-PHASE_WINDOW,a),('during',a,b),('after',b,b+PHASE_WINDOW)]:
                first,last = max(left,start),min(right,end)
                ranges = _subtract(first,last,cuts)
                data = _summary(ranges,intervals,points,edges,verified_peak,
                                ('chat_count','entry_count','like_delta','follow_events','gift_quantity','known_diamonds'))
                phases.append({'key':key,'from':first if first<last else None,'to':last if first<last else None,
                               'excluded_seconds':max(0,last-first)-data['duration'],**data})
        fans = {'first':scene['followers_first'],'first_at':scene['followers_first_at'],
                'end':scene['followers_end'],'end_at':scene['followers_end_at']}
        fans['net'] = fans['end']-fans['first'] if fans['end'] is not None and fans['first'] is not None else None
        snapshot = self.connection.execute('''SELECT followers,at,source FROM audience_followers_daily
            WHERE anchor_id=? AND at<=? ORDER BY day DESC LIMIT 1''',(anchor,until)).fetchone()
        fans['latest'] = dict(snapshot) if snapshot else None
        metrics = ('online','seconds','online_peak','at','popularity','popularity_at','supporters','supporters_at',
                   'monitor_seconds','gift_monitor_seconds','like_seconds','unpriced_quantity',*ACTIVITY)
        # Edge buckets are not divisible. Emit only dated observations in the selection.
        for row in intervals:
            if left<=row['minute'] and row['minute']+row['interval_seconds']<=right: continue
            for field in metrics:
                if field not in ('online','at','popularity','popularity_at','supporters','supporters_at'):
                    row[field]=None
            for metric,stamp in [('online','at'),('popularity','popularity_at'),('supporters','supporters_at')]:
                if row[stamp] is None or not left<=row[stamp]<right:
                    row[stamp]=row[metric]=None
            row['continuous_from']=None
        minute_net = self._audience_deltas(list(reversed(intervals)),len(intervals))
        interval_view = [{key: row[key] for key in ('minute','interval_seconds',*metrics)} |
                         {'online_net': item['online_net'] if row['continuous_from'] is not None else None,
                          'complete':left<=row['minute'] and row['minute']+row['interval_seconds']<=right}
                         for row,item in zip(intervals,reversed(minute_net))]
        return {'streamer':dict(streamer),'room_id':room,'from':left,'to':right,'scene_from':start_of_scene,'scene_to':until,
                'confirmed_end':scene['detected_end_at'],'summary':value,'online':points,'intervals':interval_view,
                'levels': [{'from':([0]+list(LEVELS))[i],'to':(*LEVELS,None)[i],'seconds':seconds}
                           for i,seconds in enumerate(levels)],
                'movements':_online_movements(edges),'followers':fans,'pk':rounds,'selected_pk':chosen,'phases':phases,
                'tickets':self._analysis_tickets(identifier,room,left,right,now)}
