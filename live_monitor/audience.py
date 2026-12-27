"""Minute coverage and durable live-session statistics from verified observations."""
import math
import hmac
import json
import time
from collections import OrderedDict, deque

from .read_model import read_query
from .reporting import day_key, day_start
from .session_metrics import exact_count


MAX_SAMPLE_GAP = 30
MINUTE_RETENTION_DAYS = 90
EVENT_LAG_SECONDS = 60
RATE_SAMPLE_SECONDS = 5
RATE_BASELINE_TOLERANCE = 15
BUCKET_SUMS = ('chat_count', 'entry_count', 'like_delta', 'follow_events', 'share_events', 'club_joins', 'club_upgrades',
               'gift_quantity', 'known_diamonds', 'unpriced_quantity', 'pk_seconds', 'rank_seconds',
               'monitor_seconds', 'gift_monitor_seconds', 'like_seconds')
BUCKET_LAST = {'popularity': 'popularity_at', 'supporters': 'supporters_at', 'rank': 'rank_at'}
EXTRA_BUCKET_COLUMNS = {field: 'REAL' if field.endswith('_seconds') else 'INTEGER' for field in BUCKET_SUMS}
EXTRA_BUCKET_COLUMNS.update({field: 'INTEGER' for field in BUCKET_LAST})
EXTRA_BUCKET_COLUMNS.update({stamp: 'REAL' for stamp in BUCKET_LAST.values()})
EXTRA_BUCKET_COLUMNS.update(popularity_peak='INTEGER', best_rank='INTEGER', event_sources='INTEGER',
                            pk_state='TEXT', pk_at='REAL')
PEAK_COLUMNS = ('message_online_peak', 'sample_online_peak', 'observed_popularity_peak', 'observed_supporters_peak')
EXTRA_BUCKET_COLUMNS.update(dict.fromkeys(PEAK_COLUMNS,'INTEGER'))
BUCKET_COLUMNS = ('seconds', 'weighted', 'online_peak', 'online', 'at', 'source', 'continuous_from', *EXTRA_BUCKET_COLUMNS)
SUMMARY_SUMS = (*BUCKET_SUMS, 'online_weighted')
SUMMARY_ASSIGNMENTS = ','.join(f'{field}=CASE WHEN :{field} IS NULL THEN {field} ELSE COALESCE({field},0)+:{field} END'
                               for field in SUMMARY_SUMS)


def _sum_column(field):
    return f'{field}=CASE WHEN excluded.{field} IS NULL THEN {field} ELSE COALESCE({field},0)+excluded.{field} END'


def _extreme_column(field, function):
    return f'{field}=CASE WHEN excluded.{field} IS NULL THEN {field} ELSE {function}(COALESCE({field},excluded.{field}),excluded.{field}) END'


def _last_columns(value, stamp):
    return (f'{value}=CASE WHEN excluded.{stamp}>=COALESCE({stamp},0) THEN excluded.{value} ELSE {value} END',
            f'{stamp}=MAX(COALESCE({stamp},excluded.{stamp}),COALESCE(excluded.{stamp},{stamp}))')


RANK_COLUMNS = (*BUCKET_LAST, *BUCKET_LAST.values(), 'popularity_peak', 'best_rank')
RANK_ASSIGNMENTS = tuple(item for field, stamp in BUCKET_LAST.items() for item in _last_columns(field, stamp))
RANK_EXTREMES = (_extreme_column('popularity_peak', 'MAX'), _extreme_column('best_rank', 'MIN'))
BUCKET_ASSIGNMENTS = ','.join(('seconds=seconds+excluded.seconds', 'weighted=weighted+excluded.weighted',
    _extreme_column('online_peak', 'MAX'), *_last_columns('online', 'at'),
    *(f'{field}=CASE WHEN excluded.at>=COALESCE(at,0) THEN excluded.{field} ELSE {field} END'
      for field in ('source', 'continuous_from')), *(_sum_column(field) for field in BUCKET_SUMS),
    *RANK_ASSIGNMENTS, *RANK_EXTREMES, *(_extreme_column(field,'MAX') for field in PEAK_COLUMNS), *_last_columns('pk_state','pk_at'),
    'event_sources=CASE WHEN excluded.event_sources IS NULL THEN event_sources ELSE COALESCE(event_sources,0)|excluded.event_sources END'))


def rollup_minutes(rows):
    result = {'seconds': 0., 'weighted': 0.}
    for row in rows:
        for field in ('seconds','weighted',*BUCKET_SUMS):
            if row[field] is not None:
                result[field] = result.get(field,0)+row[field]
        for field, combine in [('online_peak',max),('popularity_peak',max),('best_rank',min),*((key,max) for key in PEAK_COLUMNS)]:
            if row[field] is not None:
                result[field]=combine(result.get(field,row[field]),row[field])
        for field, stamp in (*BUCKET_LAST.items(),('online','at'),('pk_state','pk_at')):
            if row[stamp] is not None and row[stamp]>=result.get(stamp,0):
                result.update({field:row[field],stamp:row[stamp]})
                if field=='online':result.update(source=row['source'],continuous_from=row['continuous_from'])
        if row['event_sources'] is not None:
            result['event_sources']=result.get('event_sources',0)|row['event_sources']
    return result


def minute_at(at):
    return int(at // 60) * 60


def remember_rate_sample(history, at, value):
    if history and int(history[-1][0] // RATE_SAMPLE_SECONDS) == int(at // RATE_SAMPLE_SECONDS):
        history[-1] = (at, value)
    else:
        history.append((at, value))


def window_change(history, seconds):
    if not history:
        return None
    end, value = history[-1]
    target = end - seconds
    # Compare real endpoints, after observing at least the requested interval.
    for start, baseline in reversed(history):
        if start <= target:
            if target - start > RATE_BASELINE_TOLERANCE:
                return None
            return value - baseline, baseline, end - start
    return None


class OnlineTraffic:
    def __init__(self):
        self.previous = None
        self.minutes = {}
        self.seen = OrderedDict()
        self.likes = None
        self.like_interval = False
        self.last_packet = None
        self.fast_ranks = {}
        self.last_rank_values = {}
        self.pk_sample = None
        self.last_pk_at = 0
        self.rank_sample = None
        self.recent_online = deque(maxlen=186)
        self.recent_likes = deque(maxlen=18)
        self.online_windows = None
        self.like_window = None
        self.like_fence = 0

    def disconnect(self):
        self.previous = None
        self.likes = None
        self.pk_sample = None
        self.last_packet = None
        self.recent_online.clear()
        self.recent_likes.clear()
        self.online_windows = None
        self.like_window = None
        self.like_fence = 0

    def bucket(self, at):
        return self.minutes.setdefault(minute_at(at), {'seconds': 0., 'weighted': 0.})

    def add(self, at, metric, amount=1):
        row = self.bucket(at)
        row[metric] = row.get(metric, 0) + amount

    def event(self, field, msg_id, at, now, connected_at, source):
        if not msg_id or not at or at < (connected_at or 0) or not 0 <= now-at <= EVENT_LAG_SECONDS:
            return
        if not self.first_message(field, msg_id):
            return
        self.add(at, field)
        row=self.bucket(at)
        row['event_sources']=row.get('event_sources',0)|(1 if source=='guest_ws' else 2)
        return True

    def first_message(self, field, msg_id):
        key = field, msg_id
        if not msg_id or key in self.seen:
            return False
        self.seen[key] = None
        if len(self.seen) > 8192:
            self.seen.popitem(last=False)
        return True

    def observe_likes(self, value, at, source):
        previous = self.likes
        if at <= self.like_fence or (previous and (at < previous[0] or (source == previous[2] and value < previous[1]))):
            return
        self.likes = at, value, source
        if previous and at == previous[0] and source == previous[2]:
            # One received frame can contain several cumulative endpoints.
            # Refine only an already measured interval, never bill the initial baseline.
            if self.like_interval and value > previous[1]:
                self.add(at, 'like_delta', value - previous[1])
            remember_rate_sample(self.recent_likes, at, value)
            return
        self.like_interval = bool(previous and at - previous[0] <= MAX_SAMPLE_GAP and source == previous[2])
        if self.like_interval:
            # The platform confirms a cumulative difference at the later sample.
            # Its distribution inside the preceding interval is unknown.
            self.add(at, 'like_delta', value - previous[1])
            self.observe_duration(previous[0], at, 'like_seconds')
        else:
            self.recent_likes.clear()
            self.like_window = None
        remember_rate_sample(self.recent_likes, at, value)

    def interrupt_likes(self, at):
        # A newer native decrease cannot bridge two cumulative baselines.
        # The confirmed room total remains governed by session_metrics.
        if at <= max(self.like_fence, self.likes[0] if self.likes else 0):
            return
        self.like_fence = at
        self.likes = None
        self.recent_likes.clear()
        self.like_window = None

    def observe_packet(self, at, source):
        previous = self.last_packet
        if previous and at <= previous[0]:
            return
        self.last_packet = at,source
        if previous and previous[1] == source and at-previous[0] <= MAX_SAMPLE_GAP:
            self.observe_duration(previous[0],at,'monitor_seconds')
            if source=='gift_ws':self.observe_duration(previous[0],at,'gift_monitor_seconds')

    def observe_fast_rank(self, row, now):
        hour=int(now//3600)*3600
        if row.get('hour_start')!=hour:
            return
        for field, stamp in (('popularity','popularity_value_at'),('supporters','supporters_at')):
            value, at = row.get(field), row.get(stamp)
            if exact_count(value) and at and hour<=at<=now and now-at<=90 and at>self.fast_ranks.get(field,0):
                self.fast_ranks[field]=at
                key=f'observed_{field}_peak'
                bucket=self.bucket(at)
                bucket[key]=max(value,bucket.get(key,value))

    def observe_rank(self, row, now):
        hour = int(now//3600)*3600
        for field, stamp_field in BUCKET_LAST.items():
            observed, value = row.get(stamp_field), row.get(field)
            if field == 'popularity':
                observed = row.get('popularity_value_at')
            if (not exact_count(value) or (field=='rank' and value==0) or not observed or not hour <= observed <= now
                    or now-observed > 90 or observed <= self.last_rank_values.get(field, 0)):
                continue
            self.last_rank_values[field] = observed
            target = self.bucket(observed)
            target.update({field: value, stamp_field: observed})
            if field == 'popularity':
                target['popularity_peak'] = max(value, target.get('popularity_peak', value))
            if field == 'rank':
                target['best_rank'] = min(value, target.get('best_rank', value))
                previous = self.rank_sample
                self.rank_sample = observed
                if previous and int(previous//3600)*3600 == hour and 0 < observed-previous <= MAX_SAMPLE_GAP:
                    self.observe_duration(previous, observed, 'rank_seconds')

    def observe_pk(self, battle, now):
        if battle and not 0 <= now-battle[1] <= MAX_SAMPLE_GAP:
            battle = None
        previous = self.pk_sample
        self.pk_sample = battle if battle and battle[2] == 'active' else None
        if battle and battle[1]>self.last_pk_at:
            self.last_pk_at=battle[1]
            self.bucket(battle[1]).update(pk_state=battle[2],pk_at=battle[1])
        if previous and battle and previous[0] == battle[0] and 0 < battle[1]-previous[1] <= MAX_SAMPLE_GAP:
            self.observe_duration(previous[1], battle[1], 'pk_seconds')

    def observe_duration(self, start, end, field):
        while start < end:
            until = min(end, minute_at(start)+60)
            self.add(start, field, until-start)
            start = until

    def observe(self, value, at, source):
        if not exact_count(value) or not math.isfinite(at) or at <= 0:
            return
        previous = self.previous
        if previous and at < previous[0]:
            return
        continuous_from = at
        if previous and source == previous[2] and at - previous[0] <= MAX_SAMPLE_GAP:
            start, old_value, _, continuous_from = previous
            while start < at:
                end = min(at, minute_at(start) + 60)
                row = self.bucket(start)
                row['seconds'] += end - start
                row['weighted'] += old_value * (end - start)
                start = end
        else:
            self.recent_online.clear()
            self.online_windows = None
        row = self.bucket(at)
        row.update(online=value, at=at, source=source, continuous_from=continuous_from,
                   peak=max(value, row.get('peak', value)))
        if source in ('guest_ws','gift_ws'):
            row['message_online_peak']=max(value,row.get('message_online_peak',value))
        self.previous = at, value, source, continuous_from
        if self.recent_online and self.recent_online[-1][0] == at:
            self.recent_online[-1] = (at,value)
        else:
            remember_rate_sample(self.recent_online, at, value)

    def refresh_rates(self):
        comparisons = {}
        for minutes in (1, 5, 15):
            change = window_change(self.recent_online, minutes * 60)
            if change is not None:
                delta, base, seconds = change
                comparisons[str(minutes)] = {'delta': delta, 'percent': delta * 100 / base if base else None,
                                             'seconds': seconds}
        self.online_windows = (self.previous[0], self.previous[2], comparisons) if comparisons else None
        change = window_change(self.recent_likes, 60)
        self.like_window = {'at': self.likes[0], 'seconds': change[2], 'per_minute': change[0] * 60 / change[2]} if change else None

    def rates(self, now, online_source):
        values = {}
        online = self.online_windows
        if online and online[1] == online_source and 0 <= now - online[0] <= MAX_SAMPLE_GAP:
            values.update(online_changes=online[2], online_compared_at=online[0])
        if self.like_window and 0 <= now - self.like_window['at'] <= MAX_SAMPLE_GAP:
            values['recent_likes'] = self.like_window
        elif self.likes and 0 <= now - self.likes[0] <= MAX_SAMPLE_GAP and self.recent_likes:
            values['like_window_seconds'] = int(self.likes[0] - self.recent_likes[0][0])
        return values


class AudienceStorage:
    def _init_audience(self):
        self.connection.executescript('''
            CREATE TABLE IF NOT EXISTS audience_sessions(
              anchor_id TEXT NOT NULL, room_id TEXT NOT NULL, first_seen REAL NOT NULL,
              last_live_at REAL NOT NULL, detected_end_at REAL, end_source TEXT,
              online_seconds REAL NOT NULL DEFAULT 0, online_weighted REAL NOT NULL DEFAULT 0,
              online_peak INTEGER, final_popularity INTEGER, final_popularity_at REAL,
              PRIMARY KEY(anchor_id,room_id));
            CREATE INDEX IF NOT EXISTS audience_sessions_recent
              ON audience_sessions(anchor_id,first_seen DESC,room_id DESC);
            CREATE INDEX IF NOT EXISTS audience_sessions_open
              ON audience_sessions(anchor_id,last_live_at) WHERE detected_end_at IS NULL;
            CREATE TABLE IF NOT EXISTS audience_minutes(
              anchor_id TEXT NOT NULL, room_id TEXT NOT NULL, minute INTEGER NOT NULL,
              seconds REAL NOT NULL, weighted REAL NOT NULL, online_peak INTEGER,
              online INTEGER, at REAL, source TEXT, continuous_from REAL,
              PRIMARY KEY(anchor_id,room_id,minute));
            CREATE TABLE IF NOT EXISTS audience_days(
              anchor_id TEXT NOT NULL, day TEXT NOT NULL, room_id TEXT NOT NULL,
              online_seconds REAL NOT NULL DEFAULT 0,
              PRIMARY KEY(anchor_id,day,room_id));
            CREATE TABLE IF NOT EXISTS audience_daily_totals(
              anchor_id TEXT NOT NULL,day TEXT NOT NULL,sessions INTEGER NOT NULL DEFAULT 0,
              online_seconds REAL NOT NULL DEFAULT 0,PRIMARY KEY(anchor_id,day));
            CREATE INDEX IF NOT EXISTS audience_expiring_minutes ON audience_minutes(minute);
            CREATE TABLE IF NOT EXISTS audience_five_minutes(
              anchor_id TEXT NOT NULL, room_id TEXT NOT NULL, minute INTEGER NOT NULL,
              seconds REAL NOT NULL, weighted REAL NOT NULL, online_peak INTEGER,
              online INTEGER, at REAL, source TEXT, continuous_from REAL,
              PRIMARY KEY(anchor_id,room_id,minute));
            CREATE TABLE IF NOT EXISTS audience_hours(
              anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,hour INTEGER NOT NULL,
              popularity INTEGER,supporters INTEGER,rank INTEGER,
              popularity_at REAL,supporters_at REAL,rank_at REAL,popularity_peak INTEGER,best_rank INTEGER,
              PRIMARY KEY(anchor_id,room_id,hour));
            CREATE TABLE IF NOT EXISTS audience_maintenance(
              id INTEGER PRIMARY KEY CHECK(id=1),last_checked_at REAL,last_rollup_at REAL,
              archived_minutes INTEGER NOT NULL DEFAULT 0,last_prune_at REAL);
            INSERT OR IGNORE INTO audience_maintenance(id) VALUES(1);
            CREATE TABLE IF NOT EXISTS audience_gift_totals(
              anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,through_end REAL NOT NULL,
              unique_senders INTEGER NOT NULL, PRIMARY KEY(anchor_id,room_id));
            CREATE TABLE IF NOT EXISTS audience_sender_archive(
              anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,token BLOB NOT NULL,
              PRIMARY KEY(anchor_id,room_id,token)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS audience_followers_daily(
              anchor_id TEXT NOT NULL,day TEXT NOT NULL,followers INTEGER NOT NULL,
              at REAL NOT NULL,source TEXT NOT NULL,PRIMARY KEY(anchor_id,day)) WITHOUT ROWID;
        ''')
        additions = {key: EXTRA_BUCKET_COLUMNS[key] for key in (*BUCKET_SUMS, 'popularity_peak', 'best_rank', *PEAK_COLUMNS)}
        with self.connection:
            for table, definition in (
                ('audience_minutes', EXTRA_BUCKET_COLUMNS), ('audience_five_minutes', EXTRA_BUCKET_COLUMNS),
                ('audience_sessions', {**additions,'archived_senders':'INTEGER','followers_first':'INTEGER',
                    'followers_first_at':'REAL','followers_end':'INTEGER','followers_end_at':'REAL','followers_source':'TEXT'}),
                ('audience_daily_totals', {**additions, 'online_weighted': 'REAL', 'online_peak': 'INTEGER'}),
                ('audience_hours',dict.fromkeys(PEAK_COLUMNS,'INTEGER')),
                ('audience_gift_totals',{'coverage':'TEXT'}),
            ):
                present = {row[1] for row in self.connection.execute(f'PRAGMA table_info({table})')}
                for column, kind in definition.items():
                    if column not in present:
                        self.connection.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
            self.connection.execute('DROP INDEX IF EXISTS audience_completed_gifts')
            self.connection.execute('''CREATE INDEX IF NOT EXISTS audience_completed_sender_evidence
                ON audience_sessions(first_seen DESC)
                WHERE detected_end_at IS NOT NULL AND (gift_quantity>0 OR archived_senders=1)''')
            self.connection.execute('''CREATE TRIGGER IF NOT EXISTS audience_mark_archived_sender
                AFTER INSERT ON audience_sender_archive BEGIN
                  UPDATE audience_sessions SET archived_senders=1 WHERE anchor_id=NEW.anchor_id AND room_id=NEW.room_id
                  AND archived_senders IS NULL;
                END''')

    def _audience_donor_migration(self, retention_cutoff):
        with self.connection:
            if self.connection.execute("SELECT 1 FROM schema_migrations WHERE name='audience_sender_archive'").fetchone():
                return
            previous=self.connection.execute('SELECT last_prune_at FROM audience_maintenance WHERE id=1').fetchone()[0]
            if previous is not None:
                cutoff=retention_cutoff(previous)
                self.connection.execute('INSERT OR IGNORE INTO settings VALUES(?,?)',
                                        ('audience_sender_legacy_cutoff',json.dumps(cutoff)))
            self.connection.execute("INSERT INTO schema_migrations VALUES('audience_sender_archive',?)",(time.time(),))

    def _register_audience_sender_token(self):
        key=self.salt.encode('utf-8')

        def token(anchor, room, sender):
            # Input is the existing ledger's sender hash. Scope the retained
            # digest to this scene so it cannot link visitors across rooms.
            return hmac.digest(key, '\0'.join(('audience-sender',anchor,room,sender)).encode('utf-8'), 'sha256')

        self.connection.create_function('audience_sender_token',3,token,deterministic=True)

    def _archive_expiring_audience_senders(self, cutoff):
        self.connection.execute('''INSERT OR IGNORE INTO audience_sender_archive(anchor_id,room_id,token)
            SELECT anchor_id,room_id,audience_sender_token(anchor_id,room_id,sender_key) FROM (
                SELECT DISTINCT s.anchor_id,g.room_id,g.sender_key FROM gifts g
                JOIN streamers a ON a.id=g.streamer_id
                JOIN audience_sessions s ON s.anchor_id=a.anchor_id AND s.room_id=g.room_id
                WHERE g.observed_at<? AND g.sender_key IS NOT NULL AND g.sender_key!='' AND g.quantity>0)''',(cutoff,))

    def _audience_live(self, anchor, room, at):
        self.connection.execute('''INSERT INTO audience_sessions
            (anchor_id,room_id,first_seen,last_live_at) VALUES (?,?,?,?)
            ON CONFLICT(anchor_id,room_id) DO UPDATE SET last_live_at=excluded.last_live_at
            WHERE excluded.last_live_at>last_live_at AND detected_end_at IS NULL''', (anchor, room, at, at))
        self._audience_day(anchor, day_key(at), room)

    def _audience_day(self, anchor, day, room):
        inserted = self.connection.execute('INSERT OR IGNORE INTO audience_days(anchor_id,day,room_id) VALUES(?,?,?)',
                                           (anchor,day,room)).rowcount
        if inserted:
            self.connection.execute('''INSERT INTO audience_daily_totals(anchor_id,day,sessions) VALUES(?,?,1)
                ON CONFLICT(anchor_id,day) DO UPDATE SET sessions=sessions+1''',(anchor,day))

    def note_audience_live(self, anchor, room, at):
        with self.lock, self.connection:
            self.connection.execute('''UPDATE audience_sessions SET detected_end_at=?,end_source='next_room'
                WHERE anchor_id=? AND room_id<>? AND detected_end_at IS NULL AND last_live_at<=?''',
                (at, anchor, room, at))
            self.connection.execute('''UPDATE audience_sessions SET detected_end_at=NULL,end_source=NULL,
                followers_end=NULL,followers_end_at=NULL
                WHERE anchor_id=? AND room_id=? AND detected_end_at<?''', (anchor, room, at))
            self._audience_live(anchor, room, at)

    def end_audience(self, anchor, room, at, source):
        with self.lock, self.connection:
            if room is None:
                row = self.connection.execute('''SELECT room_id FROM audience_sessions
                    WHERE anchor_id=? AND detected_end_at IS NULL ORDER BY first_seen DESC,room_id DESC LIMIT 1''', (anchor,)).fetchone()
                if not row:
                    return
                room = row['room_id']
            self.connection.execute('''UPDATE audience_sessions SET detected_end_at=?,end_source=?
                WHERE anchor_id=? AND room_id=? AND detected_end_at IS NULL AND last_live_at<=?''',
                (at, source, anchor, room, at))

    def save_audience_followers(self, anchor, count, at, source, room=None, state=None):
        with self.lock, self.connection:
            self.connection.execute('''INSERT INTO audience_followers_daily VALUES(?,?,?,?,?)
                ON CONFLICT(anchor_id,day) DO UPDATE SET followers=excluded.followers,at=excluded.at,source=excluded.source
                WHERE excluded.at>at''', (anchor, day_key(at), count, at, source))
            if room and state == 'live':
                self.connection.execute('''UPDATE audience_sessions SET followers_first=?,followers_first_at=?,followers_source=?
                    WHERE anchor_id=? AND room_id=? AND first_seen<=? AND detected_end_at IS NULL
                    AND followers_first IS NULL''', (count, at, source, anchor, room, at))
            elif room and state == 'offline':
                from .follower_metrics import BOUNDARY_WINDOW, ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE
                self.connection.execute('''UPDATE audience_sessions SET followers_end=?,followers_end_at=?,
                    followers_source=COALESCE(followers_source,?) WHERE anchor_id=? AND room_id=?
                    AND detected_end_at BETWEEN ? AND ? AND end_source!='next_room' AND followers_end IS NULL
                    AND (followers_source IS NULL OR followers_source=? OR
                        (? IN (?,?) AND followers_source IN (?,?)))''',
                    (count, at, source, anchor, room, at-BOUNDARY_WINDOW, at, source,
                     source, ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE, ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE))

    def init_gift_projection(self):
        # Committed together with the original gift delta, not a second ledger.
        # One outstanding row per source minute, never a per-viewer journal.
        with self.lock,self.connection:
            self.connection.execute("""CREATE TABLE IF NOT EXISTS pending_gift_minutes(
                anchor_id TEXT NOT NULL, room_id TEXT NOT NULL, minute INTEGER NOT NULL,
                quantity INTEGER NOT NULL, diamonds INTEGER, unpriced INTEGER, observed REAL NOT NULL,
                PRIMARY KEY(anchor_id,room_id,minute)) WITHOUT ROWID""")
            self._apply_gift_minutes()

    def _stage_gift_minute(self, anchor, room, at, quantity, price):
        self.connection.execute("""INSERT INTO pending_gift_minutes VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(anchor_id,room_id,minute) DO UPDATE SET
              quantity=quantity+excluded.quantity,
              diamonds=CASE WHEN excluded.diamonds IS NULL THEN diamonds ELSE COALESCE(diamonds,0)+excluded.diamonds END,
              unpriced=CASE WHEN excluded.unpriced IS NULL THEN unpriced ELSE COALESCE(unpriced,0)+excluded.unpriced END,
              observed=MAX(observed,excluded.observed)""",
            (str(anchor),str(room),minute_at(at),quantity,quantity*price if price is not None else None,
             quantity if price is None else None,at))

    def _apply_gift_minutes(self):
        rows=self.connection.execute('SELECT * FROM pending_gift_minutes ORDER BY minute').fetchall()
        for anchor,room,minute,quantity,diamonds,unpriced,observed in rows:
            # Gift observations may predate our connection. Never extend monitoring
            # coverage to the gift timestamp or reopen a closed session.
            self.connection.execute("""INSERT OR IGNORE INTO audience_sessions
                (anchor_id,room_id,first_seen,last_live_at) VALUES(?,?,?,?)""",(anchor,room,observed,observed))
            self._audience_minute(anchor,room,minute,dict(seconds=0.,weighted=0.,gift_quantity=quantity,
                                  known_diamonds=diamonds,unpriced_quantity=unpriced))
        if rows:
            self.connection.execute('DELETE FROM pending_gift_minutes')

    def commit_gift_minutes(self):
        with self.lock,self.connection:
            self._apply_gift_minutes()

    def save_audience(self, batches):
        if not batches:
            return
        with self.lock, self.connection:
            self._apply_gift_minutes()
            for anchor, room, minutes, popularity, proof in batches:
                if proof:
                    self._audience_live(anchor, room, proof)
                for minute, row in minutes.items():
                    self._audience_minute(anchor, room, minute, row)
                if popularity:
                    at, value = popularity
                    self.connection.execute('''UPDATE audience_sessions SET final_popularity=?,final_popularity_at=?
                        WHERE anchor_id=? AND room_id=? AND (final_popularity_at IS NULL OR final_popularity_at<?)''',
                        (value, at, anchor, room, at))

    def _save_bucket(self, table, anchor, room, minute, row):
        columns = ('anchor_id', 'room_id', 'minute', *BUCKET_COLUMNS)
        values = (anchor, room, minute, *(row.get(field) for field in BUCKET_COLUMNS))
        self.connection.execute(f'''INSERT INTO {table}({','.join(columns)}) VALUES({','.join('?' for _ in columns)})
            ON CONFLICT(anchor_id,room_id,minute) DO UPDATE SET {BUCKET_ASSIGNMENTS}''', values)

    def _audience_minute(self, anchor, room, minute, row):
        seconds, weighted, peak = row['seconds'], row['weighted'], row.get('peak')
        observed = row.get('at')
        table, bucket = 'audience_minutes', minute
        if minute < time.time()-86400:
            archived=minute//300*300
            if self.connection.execute('''SELECT 1 FROM audience_five_minutes
                WHERE anchor_id=? AND room_id=? AND minute=?''',(anchor,room,archived)).fetchone():
                table,bucket='audience_five_minutes',archived
        self._save_bucket(table, anchor, room, bucket, {**row, 'online_peak': peak})
        params = {field: row.get(field) for field in (*BUCKET_SUMS, 'popularity_peak', 'best_rank', *PEAK_COLUMNS)}
        params.update(anchor=anchor, room=room, day=day_key(minute), seconds=seconds,
                      online_weighted=weighted, peak=peak, observed=observed)
        summary = f'''online_seconds=online_seconds+:seconds,{SUMMARY_ASSIGNMENTS},
            online_peak=MAX(COALESCE(online_peak,:peak),COALESCE(:peak,online_peak)),
            popularity_peak=MAX(COALESCE(popularity_peak,:popularity_peak),COALESCE(:popularity_peak,popularity_peak)),
            best_rank=MIN(COALESCE(best_rank,:best_rank),COALESCE(:best_rank,best_rank)),
            {','.join(f'{field}=MAX(COALESCE({field},:{field}),COALESCE(:{field},{field}))' for field in PEAK_COLUMNS)}'''
        self.connection.execute(f'''UPDATE audience_sessions SET {summary},
            last_live_at=MAX(last_live_at,COALESCE(:observed,last_live_at)) WHERE anchor_id=:anchor AND room_id=:room''', params)
        self._audience_day(anchor, params['day'], room)
        self.connection.execute(f'''UPDATE audience_daily_totals SET {summary}
            WHERE anchor_id=:anchor AND day=:day''', params)
        if any(row.get(field) is not None for field in (*BUCKET_LAST,*PEAK_COLUMNS)):
            columns=(*RANK_COLUMNS,*PEAK_COLUMNS)
            assignments=(*RANK_ASSIGNMENTS,*RANK_EXTREMES,*(_extreme_column(field,'MAX') for field in PEAK_COLUMNS))
            self.connection.execute(f'''INSERT INTO audience_hours(anchor_id,room_id,hour,{','.join(columns)})
                VALUES(?,?,?,{','.join('?' for _ in columns)})
                ON CONFLICT(anchor_id,room_id,hour) DO UPDATE SET {','.join(assignments)}''',
                (anchor, room, minute//3600*3600, *(row.get(field) for field in columns)))

    def compact_audience(self, now=None, *, groups=64):
        now = time.time() if now is None else now
        days = self.setting('audience_minute_retention_days', MINUTE_RETENTION_DAYS)
        if type(days) is not int or not 1 <= days <= 3650:
            days = MINUTE_RETENTION_DAYS
        cutoff = int((now-days*86400)//300)*300
        with self.lock, self.connection:
            keys = self.connection.execute('''SELECT anchor_id,room_id,minute FROM audience_minutes
                WHERE minute<? ORDER BY minute LIMIT ?''', (cutoff, groups)).fetchall()
            buckets = dict.fromkeys((row['anchor_id'], row['room_id'], row['minute']//300*300) for row in keys)
            archived = 0
            for anchor, room, start in buckets:
                source = self.connection.execute('''SELECT * FROM audience_minutes WHERE anchor_id=? AND room_id=?
                    AND minute>=? AND minute<? ORDER BY minute''', (anchor, room, start, start+300)).fetchall()
                self._save_bucket('audience_five_minutes', anchor, room, start, rollup_minutes(source))
                self.connection.execute('DELETE FROM audience_minutes WHERE anchor_id=? AND room_id=? AND minute>=? AND minute<?',
                                        (anchor, room, start, start+300))
                archived += len(source)
            self.connection.execute('''UPDATE audience_maintenance SET last_checked_at=?,
                last_rollup_at=CASE WHEN ?>0 THEN ? ELSE last_rollup_at END,archived_minutes=archived_minutes+? WHERE id=1''',
                (now, archived, now, archived))
            return archived

    @read_query
    def audience_closed_donors(self):
        candidates = self.connection.execute('''SELECT s.anchor_id,s.room_id,s.detected_end_at,s.first_seen,g.unique_senders
            FROM audience_sessions s LEFT JOIN audience_gift_totals g ON g.anchor_id=s.anchor_id AND g.room_id=s.room_id
            WHERE s.detected_end_at IS NOT NULL AND (s.gift_quantity>0 OR s.archived_senders=1)
              AND (g.through_end IS NULL OR g.through_end!=s.detected_end_at)
            ORDER BY s.first_seen LIMIT 4''').fetchall()
        if not candidates:
            return []
        self._register_audience_sender_token()
        cutoff=self.setting('audience_sender_legacy_cutoff',0)
        result=[]
        for anchor,room,ended,first,previous in candidates:
            count = self.connection.execute('''SELECT COUNT(*) FROM (
                SELECT token FROM audience_sender_archive WHERE anchor_id=? AND room_id=?
                UNION
                SELECT audience_sender_token(?,?,g.sender_key) FROM streamers a
                   JOIN gifts g ON g.streamer_id=a.id AND g.room_id=? WHERE a.anchor_id=?
                   AND g.sender_key IS NOT NULL AND g.sender_key!='' AND g.quantity>0)''',
                (anchor,room,anchor,room,room,anchor)).fetchone()[0]
            floor=max(previous or 0,count)
            coverage='partial' if first<cutoff or floor>count else 'observed'
            result.append((anchor,room,ended,floor,coverage))
        return result

    def save_audience_donors(self, summaries):
        if not summaries:
            return
        with self.lock, self.connection:
            self.connection.executemany('''INSERT INTO audience_gift_totals(anchor_id,room_id,through_end,unique_senders,coverage)
                SELECT ?,?,?,?,? WHERE EXISTS (SELECT 1 FROM audience_sessions WHERE anchor_id=? AND room_id=? AND detected_end_at=?)
                ON CONFLICT(anchor_id,room_id) DO UPDATE SET through_end=excluded.through_end,
                    unique_senders=excluded.unique_senders,coverage=excluded.coverage''',
                ((*row,*row[:3]) for row in summaries))

    @read_query
    @read_query
    def live_calendar(self, identifier, now=None):
        streamer = self.connection.execute('SELECT anchor_id FROM streamers WHERE id=? AND removed=0',
                                           (identifier,)).fetchone()
        if streamer is None:
            return None
        today = day_key(time.time() if now is None else now)
        month = today[:7]
        days = self.connection.execute('''SELECT day FROM audience_daily_totals
            WHERE anchor_id=? AND day BETWEEN ? AND ? AND sessions>0 ORDER BY day''',
            (streamer['anchor_id'], month+'-01', today))
        return {'month': month, 'today': today, 'days': [row['day'] for row in days]}

    @read_query
    def workbench_metrics(self, anchors, rooms, now=None):
        from .follower_metrics import ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE
        profiles=(ACCOUNT_PROFILE_SOURCE,PROFILE_SOURCE)*2
        today=day_key(time.time() if now is None else now)
        month=today[:7]
        followers=self.connection.execute('''SELECT targets.value AS anchor_id,f.followers,f.at AS followers_at,
          CASE WHEN f.source=p.source OR (f.source IN (?,?) AND p.source IN (?,?))
               THEN f.followers-p.followers END AS followers_net,
          (SELECT COUNT(*) FROM audience_daily_totals d WHERE d.anchor_id=targets.value
           AND d.day BETWEEN ? AND ? AND d.sessions>0) AS month_live_days, ? AS live_month
          FROM json_each(?) AS targets LEFT JOIN audience_followers_daily f ON f.anchor_id=targets.value
          AND f.day=(SELECT day FROM audience_followers_daily WHERE anchor_id=targets.value ORDER BY day DESC LIMIT 1)
          LEFT JOIN audience_followers_daily p ON p.anchor_id=f.anchor_id AND p.day=date(f.day,'-1 day')''',
          (*profiles,month+'-01',today,month,json.dumps(anchors)))
        by_anchor={row['anchor_id']:dict(row) for row in followers}
        sessions=self.connection.execute('''SELECT s.anchor_id,s.room_id,s.monitor_seconds,s.online_seconds,s.online_weighted,s.like_seconds,s.like_delta,
          CASE WHEN s.online_seconds>0 THEN s.online_weighted/s.online_seconds END AS average_online,
          s.chat_count,s.entry_count,s.follow_events,s.share_events,s.club_joins,s.club_upgrades
          FROM json_each(?) AS wanted CROSS JOIN audience_sessions s
            ON s.anchor_id=json_extract(wanted.value,'$[0]') AND s.room_id=json_extract(wanted.value,'$[1]')''',
          (json.dumps(rooms),))
        return by_anchor,{(row['anchor_id'],row['room_id']):dict(row) for row in sessions}

    @read_query
    def audience_detail(self, identifier, room_id=None, before=None, before_room=None, before_day=None, now=None,
                        before_followers=None):
        now = time.time() if now is None else now
        streamer = self.connection.execute('SELECT anchor_id FROM streamers WHERE id=?', (identifier,)).fetchone()
        if not streamer or streamer['anchor_id'] in ('', '0'):
            return None
        anchor = streamer['anchor_id']
        day = day_key(now)
        date_limit = before_day or day_key(day_start(day) + 86400)
        daily = self.connection.execute(f'''SELECT day,sessions,online_seconds,
            online_weighted/NULLIF(online_seconds,0) average_online,online_peak,popularity_peak,best_rank,{','.join((*BUCKET_SUMS,*PEAK_COLUMNS))}
            FROM audience_daily_totals WHERE anchor_id=? AND day<? ORDER BY day DESC LIMIT 31''',
            (anchor, date_limit)).fetchall()
        session_select = '''SELECT s.*,NULLIF(g.unique_senders,0) unique_senders,g.coverage sender_coverage
            FROM audience_sessions s LEFT JOIN audience_gift_totals g
            ON g.anchor_id=s.anchor_id AND g.room_id=s.room_id AND g.through_end=s.detected_end_at'''
        sessions = self.connection.execute(session_select+''' WHERE s.anchor_id=? AND (first_seen,s.room_id)<(?,?)
            ORDER BY first_seen DESC,s.room_id DESC LIMIT 21''', (anchor, before or now + 1, before_room or '')).fetchall()
        room = self.connection.execute(session_select+' WHERE s.anchor_id=? AND s.room_id=?',
                                       (anchor, room_id)).fetchone() if room_id else None
        result = {'today': next((dict(r) for r in daily if r['day'] == day), None),
                  'days': [dict(r) for r in daily[:30]], 'sessions': [self._audience_summary(r) for r in sessions[:20]],
                  'next_before': [sessions[19]['first_seen'], sessions[19]['room_id']] if len(sessions) > 20 else None,
                  'next_before_day': daily[29]['day'] if len(daily) > 30 else None,
                  'room': self._audience_summary(room) if room else None}
        from .follower_metrics import ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE
        followers = [dict(r) for r in self.connection.execute('''SELECT d.day,d.followers,d.at,d.source,
            CASE WHEN d.source=p.source OR (d.source IN (?,?) AND p.source IN (?,?)) THEN d.followers-p.followers END net
            FROM audience_followers_daily d LEFT JOIN audience_followers_daily p
            ON p.anchor_id=d.anchor_id AND p.day=date(d.day,'-1 day')
            WHERE d.anchor_id=? AND d.day<? ORDER BY d.day DESC LIMIT 31''',
            (ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE, ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE,
             anchor, before_followers or day_key(day_start(day) + 86400)))]
        result['followers'] = followers[:30]
        result['next_before_followers'] = followers[29]['day'] if len(followers) > 30 else None
        if room:
            minutes = self._audience_intervals(anchor, room_id, 0, now + 1, 31)
            result['minutes'] = self._audience_deltas(minutes)
            result['hours'] = [dict(r) for r in self.connection.execute('''SELECT * FROM audience_hours
                WHERE anchor_id=? AND room_id=? ORDER BY hour DESC LIMIT 48''',(anchor,room_id))]
        return result

    def _audience_intervals(self, anchor, room, start, end, limit):
        result = []
        for table, seconds in [('audience_minutes',60), ('audience_five_minutes',300)]:
            result.extend({**dict(r),'interval_seconds':seconds} for r in self.connection.execute(
                f'''SELECT * FROM {table} WHERE anchor_id=? AND room_id=? AND minute>=? AND minute<?
                    ORDER BY minute DESC LIMIT ?''',(anchor,room,start,end,limit)))
        return sorted(result,key=lambda r:r['minute'],reverse=True)[:limit]

    def _session_trend_archive(self, anchor, room, start, end):
        points = []
        stamps = (('online','at'),('popularity','popularity_at'),('supporters','supporters_at'))
        boundaries = dict.fromkeys((field for field,_ in stamps),end)
        for table, grain in (('audience_minutes',60),('audience_five_minutes',300)):
            upper = max(boundaries.values())
            if upper <= start:
                break
            bucket = grain * max(1, math.ceil((upper-start)/(3600*grain)))
            rows = self.connection.execute(f'''SELECT * FROM (
                SELECT minute,at,online,continuous_from,popularity,popularity_at,supporters,supporters_at,
                ROW_NUMBER() OVER (PARTITION BY minute / ? ORDER BY minute DESC) sample
                FROM {table} WHERE anchor_id=? AND room_id=? AND minute>=? AND minute<?
                AND ((online IS NOT NULL AND at>=? AND at<?)
                  OR (popularity IS NOT NULL AND popularity_at>=? AND popularity_at<?)
                  OR (supporters IS NOT NULL AND supporters_at>=? AND supporters_at<?))
                ) WHERE sample=1 ORDER BY minute''', (bucket,anchor,room,int(start//grain)*grain,upper,
                    start,boundaries['online'],start,boundaries['popularity'],start,boundaries['supporters'])).fetchall()
            first = dict(boundaries)
            for row in rows:
                merged = {}
                for field, stamp in stamps:
                    at = row[stamp]
                    if at is not None and start <= at < boundaries[field] and row[field] is not None:
                        point = merged.setdefault(at,{'at':at,'room_id':room,'hour_start':int(at//3600)*3600,
                                                      'interval_seconds':grain,'display_bucket':bucket})
                        point[field] = row[field]
                        if field=='online':point['continuous_from']=row['continuous_from']
                        first[field]=min(first[field],row['minute'])
                points.extend(merged.values())
            boundaries=first
        return sorted(points,key=lambda point:point['at'])

    @read_query
    def audience_intervals(self, identifier, room, start, end, limit):
        anchor = self.connection.execute('SELECT anchor_id FROM streamers WHERE id=?',(identifier,)).fetchone()
        if not anchor or anchor['anchor_id'] in ('','0'):
            return None
        return self._audience_deltas(self._audience_intervals(anchor['anchor_id'],room,start,end,limit+1), limit)

    @staticmethod
    def _audience_summary(row):
        result = dict(row)
        seconds = result['online_seconds']
        result['average_online'] = result.pop('online_weighted') / seconds if seconds > 0 else None
        first, end = result['followers_first'], result['followers_end']
        result['followers_net'] = end - first if first is not None and end is not None else None
        return result

    @staticmethod
    def _audience_deltas(rows, limit=30):
        result = []
        for index, row in enumerate(rows[:limit]):
            previous = rows[index + 1] if index + 1 < len(rows) else None
            contiguous = (previous and previous['minute'] + previous['interval_seconds'] == row['minute']
                          and previous['interval_seconds'] == row['interval_seconds'] and row['online'] is not None
                          and previous['online'] is not None and row['continuous_from'] == previous['continuous_from'])
            result.append({'minute': row['minute'], 'online': row['online'], 'observed_at': row['at'],
                           'seconds': row['seconds'], 'source': row['source'],
                           'interval_seconds': row['interval_seconds'], 'online_peak':row['online_peak'],
                           'average_online':row['weighted']/row['seconds'] if row['seconds'] else None,
                           **{key: row[key] for key in (*BUCKET_SUMS, *RANK_COLUMNS, *PEAK_COLUMNS,'event_sources','pk_state','pk_at')},
                           'online_net': row['online'] - previous['online'] if contiguous else None})
        return result
