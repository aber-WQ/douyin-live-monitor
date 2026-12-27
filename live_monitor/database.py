"""SQLite persistence, cumulative gift deduplication and seven-calendar-day retention."""

from collections import OrderedDict
import json
from .trends import Trends
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
import uuid
from .reporting import Reporting
from .today_gifts import TodayGifts
from .read_model import ReaderPool, read_query
from .identities import identity_filter, representative
from .gift_accounting import counter as gift_counter,evidence as gift_evidence,sent_time,UnreliableGift,describe,metadata_changed
from .gift_identity import resolve_event,link_event
from .gift_compat import legacy_counter
from .session_metrics import FIELDS as SESSION_METRIC_FIELDS, stored_values
from .audience import AudienceStorage
from .rank_history import RankHistoryStorage
from .stream_analysis import StreamAnalysis
from .fan_club_rank import FanClubSnapshotStorage


SHANGHAI = timezone(timedelta(hours=8))


def retention_cutoff(timestamp=None):
    local = datetime.fromtimestamp(timestamp or time.time(), SHANGHAI)
    first_day = local.date() - timedelta(days=6)
    return datetime.combine(first_day, datetime.min.time(), SHANGHAI).timestamp()


def gift_rejection(message, room_id, monitor_since, anchor_id, scope='anchor'):
    created = message.common.create_time
    if created > 10**12:
        created /= 1000
    if created and created < monitor_since:
        return 'old_message'
    if message.common.room_id and str(message.common.room_id) != str(room_id):
        return 'wrong_room'
    recipient = str(message.to_user.id or message.to_user.id_str or '')
    if scope != 'room' and recipient and anchor_id and recipient != str(anchor_id):
        return 'other_recipient'
    return None


class Database(Trends,Reporting,TodayGifts,AudienceStorage,RankHistoryStorage,StreamAnalysis,FanClubSnapshotStorage):
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.connection = sqlite3.connect(self.directory / "monitor.db", check_same_thread=False, timeout=20)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        PRAGMA busy_timeout=20000;
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS streamers (
            id TEXT PRIMARY KEY, web_rid TEXT UNIQUE NOT NULL, anchor_id TEXT NOT NULL,
            nickname TEXT NOT NULL, avatar TEXT NOT NULL DEFAULT '', url TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1, removed INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            room_id TEXT PRIMARY KEY, streamer_id TEXT NOT NULL, monitor_started_at REAL NOT NULL,
            last_seen REAL NOT NULL, ended_at REAL
        );
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY, streamer_id TEXT NOT NULL, room_id TEXT,
            at REAL NOT NULL, hour_start INTEGER, popularity INTEGER, supporters INTEGER,
            supporters_display TEXT, online INTEGER
        );
        CREATE INDEX IF NOT EXISTS snapshot_streamer_time ON snapshots(streamer_id, at);
        CREATE INDEX IF NOT EXISTS snapshot_time ON snapshots(at);
        CREATE TABLE IF NOT EXISTS gifts (
            event_key TEXT PRIMARY KEY, streamer_id TEXT NOT NULL, room_id TEXT NOT NULL,
            gift_id TEXT NOT NULL, gift_name TEXT NOT NULL, icon TEXT NOT NULL DEFAULT '',
            sender_key TEXT, quantity INTEGER NOT NULL, observed_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS gift_room_time ON gifts(streamer_id, room_id, observed_at);
        CREATE INDEX IF NOT EXISTS gift_time ON gifts(observed_at);
        CREATE INDEX IF NOT EXISTS gift_updated_time ON gifts(updated_at);
        CREATE TABLE IF NOT EXISTS gift_counter_baselines(event_key TEXT PRIMARY KEY,quantity INTEGER NOT NULL,at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS gift_legacy_days(streamer_id TEXT PRIMARY KEY,through_day TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS gift_event_links(alias TEXT PRIMARY KEY,event_key TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS gift_link_event ON gift_event_links(event_key);
        CREATE TABLE IF NOT EXISTS gift_review_days(streamer_id TEXT,day TEXT,room_id TEXT,reason TEXT,at REAL,
          PRIMARY KEY(streamer_id,day,room_id,reason));
        CREATE TABLE IF NOT EXISTS schema_migrations(name TEXT PRIMARY KEY,at REAL NOT NULL);
        """)
        self._create_rank_history()
        # Additive migration: keep all v0.1 observations; absent historical metadata
        # stays NULL rather than being inferred from today's gift prices or names.
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(gifts)")}
        for field, kind in [("sender_name", "TEXT"), ("sender_level", "INTEGER"), ("unit_diamonds", "INTEGER"), ("sent_at", "REAL"),
                            ('recipient_id','TEXT'),('recipient_name','TEXT'),('capture_scope',"TEXT NOT NULL DEFAULT 'anchor'"),
                            ('accounting_version','INTEGER NOT NULL DEFAULT 1'),('raw_group_id','TEXT'),('count_source','TEXT'),
                            ('raw_repeat_count','INTEGER'),('raw_combo_count','INTEGER'),('raw_group_count','INTEGER'),
                            ('raw_total_count','INTEGER'),('raw_repeat_end','INTEGER')]:
            if field not in columns:
                self.connection.execute(f"ALTER TABLE gifts ADD COLUMN {field} {kind}")
        streamer_columns = {row[1] for row in self.connection.execute('PRAGMA table_info(streamers)')}
        session_columns = {row[1] for row in self.connection.execute('PRAGMA table_info(sessions)')}
        for field in SESSION_METRIC_FIELDS:
            if field not in session_columns:
                self.connection.execute(f'ALTER TABLE sessions ADD COLUMN {field} {"REAL" if field.endswith("_at") else "INTEGER"}')
        if 'gift_scope' not in streamer_columns:
            self.connection.execute("ALTER TABLE streamers ADD COLUMN gift_scope TEXT NOT NULL DEFAULT 'anchor'")
        if 'gift_enabled' not in streamer_columns:
            # Existing intent survives migration, including paused/removed rows.
            self.connection.execute('ALTER TABLE streamers ADD COLUMN gift_enabled INTEGER NOT NULL DEFAULT 1')
        if 'gift_started_at' not in streamer_columns:
            self.connection.execute('ALTER TABLE streamers ADD COLUMN gift_started_at REAL')
        baseline_columns={r[1] for r in self.connection.execute('PRAGMA table_info(gift_counter_baselines)')}
        if 'intent_at' not in baseline_columns:self.connection.execute('ALTER TABLE gift_counter_baselines ADD COLUMN intent_at REAL')
        if 'base_quantity' not in baseline_columns:self.connection.execute('ALTER TABLE gift_counter_baselines ADD COLUMN base_quantity INTEGER NOT NULL DEFAULT 0')
        if 'group_name' not in streamer_columns:
            self.connection.execute("ALTER TABLE streamers ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")
        for key,definition in {'favorite':'INTEGER NOT NULL DEFAULT 0','note':"TEXT NOT NULL DEFAULT ''",
                               'tags':"TEXT NOT NULL DEFAULT '[]'"}.items():
            if key not in streamer_columns:
                self.connection.execute(f'ALTER TABLE streamers ADD COLUMN {key} {definition}')
        if 'sort_order' not in streamer_columns:
            self.connection.execute('ALTER TABLE streamers ADD COLUMN sort_order INTEGER')
            ordered = self.connection.execute('SELECT id FROM streamers ORDER BY created_at,rowid').fetchall()
            self.connection.executemany('UPDATE streamers SET sort_order=? WHERE id=?',
                                        [(index, row['id']) for index,row in enumerate(ordered)])
        self.connection.execute("CREATE INDEX IF NOT EXISTS gift_streamer_observed ON gifts(streamer_id, observed_at)")
        self.connection.execute("CREATE INDEX IF NOT EXISTS gift_streamer_room_updated ON gifts(streamer_id, room_id, updated_at)")
        self.connection.execute('CREATE INDEX IF NOT EXISTS gift_donor_latest ON gifts(streamer_id,room_id,sender_key,updated_at DESC,event_key DESC)')
        self.connection.execute('CREATE INDEX IF NOT EXISTS streamer_anchor ON streamers(anchor_id)')
        self.connection.commit()
        self.salt = self.setting("sender_salt")
        if self.setting('monitor_groups') is None:
            legacy=self.monitor_groups()
            if legacy:self.set_setting('monitor_groups',legacy)
        if not self.salt:
            self.salt = secrets.token_hex(32)
            self.set_setting("sender_salt", self.salt)
        self._init_reporting()
        self._init_audience()
        self.init_gift_projection()
        self._init_fan_club_snapshots()
        self._audience_donor_migration(retention_cutoff)
        self._register_audience_sender_token()
        if not self.connection.execute("SELECT 1 FROM schema_migrations WHERE name='gift_identity_links'").fetchone():
            with self.connection:
                self.connection.execute('''INSERT OR IGNORE INTO gift_review_days
                    SELECT streamer_id,date(observed_at,'unixepoch','+8 hours'),room_id,'legacy_identity_uncertain',MIN(observed_at)
                    FROM gifts WHERE accounting_version=2 AND event_key LIKE '%:message:%' GROUP BY streamer_id,2,room_id''')
                self.connection.execute("INSERT INTO schema_migrations VALUES('gift_identity_links',?)",(time.time(),))
        # Preserve every legacy observation; disclose the entire last mixed day.
        if self.setting('gift_accounting_v2_started_at') is None:
            with self.connection:self.connection.execute('INSERT OR IGNORE INTO gift_legacy_days SELECT streamer_id,MAX(day) FROM daily_gifts WHERE quantity>0 GROUP BY streamer_id')
            old_day=self.connection.execute('SELECT MAX(day) FROM daily_gifts WHERE quantity>0').fetchone()[0]
            self.set_setting('gift_accounting_legacy_through_day',old_day)
            self.set_setting('gift_accounting_v2_started_at',time.time())
        self.accounting_boundary=self.setting('gift_accounting_v2_started_at')
        self.legacy_message_rooms={r[0] for r in self.connection.execute("SELECT DISTINCT room_id FROM gifts WHERE accounting_version=1 AND event_key LIKE '%:message:%'")}
        self.snapshot_revision=0
        self.read_cache={}
        self.summary_cutoffs={}
        self.readers=ReaderPool(self.directory/'monitor.db')
        from .pk_storage import initialize as initialize_pk
        initialize_pk(self.connection)
        from .chat_board import initialize as initialize_chat
        initialize_chat(self.connection)
        from .entry_board import initialize as initialize_entry
        initialize_entry(self.connection)
        from .profile_board import initialize as initialize_profile
        initialize_profile(self.connection)
        self._gift_result=threading.local()
        self._gift_order=OrderedDict()
        self.prune()

    def setting(self, key, default=None):
        with self.lock:
            row = self.connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self.lock, self.connection:
            self._write_setting(key,value)

    def _write_setting(self,key,value):
        self.connection.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value, ensure_ascii=False)))

    def workbench_settings(self):
        current = self.setting('workbench_layout', {'revision': 0, 'layout': None})
        return {'revision':current['revision'],'layout':current['layout']}

    def save_workbench_settings(self, revision, layout, writer=None, sequence=None):
        with self.lock, self.connection:
            stored = self.setting('workbench_layout', {'revision':0,'layout':None})
            current = {'revision':stored['revision'],'layout':stored['layout']}
            write = stored.get('write') or {}
            same_writer = writer is not None and writer == write.get('writer')
            if same_writer and sequence <= write['sequence']:
                return {**current,'saved':sequence == write['sequence'] and layout == current['layout']}
            # Only another write from this same document can supersede its
            # pending response. An intervening window changes the writer.
            supersedes = same_writer and write['first_revision'] <= revision < current['revision']
            if current['revision'] != revision and not supersedes:
                return {**current,'saved':False}
            if current['layout'] != layout or writer is not None:
                current = {'revision':current['revision']+1,'layout':layout}
                metadata = {'write':{'writer':writer,'sequence':sequence,
                                     'first_revision':write['first_revision'] if same_writer else revision}} if writer else {}
                self._write_setting('workbench_layout',{**current,**metadata})
            return {**current,'saved':True}

    def streamers(self):
        with self.lock:
            return [dict(row) for row in self.connection.execute("SELECT * FROM streamers WHERE removed=0 ORDER BY sort_order,created_at,id")]

    def reorder_streamers(self, identifiers):
        with self.lock, self.connection:
            current = [row['id'] for row in self.connection.execute('SELECT id FROM streamers WHERE removed=0')]
            if len(identifiers) != len(set(identifiers)) or set(identifiers) != set(current):
                raise ValueError('主播列表已变化，请刷新后重新排序')
            self.connection.executemany('UPDATE streamers SET sort_order=? WHERE id=?',
                                        [(index,identifier) for index,identifier in enumerate(identifiers)])

    def add_streamer(self, room):
        with self.lock, self.connection:
            existing = self.connection.execute("SELECT id,anchor_id FROM streamers WHERE web_rid=?", (room["web_rid"],)).fetchone()
            if existing and str(existing['anchor_id']) != str(room['anchor_id']):
                raise ValueError('这个直播入口已指向其他主播，已保留原记录，请核对链接')
            if room['anchor_id'] and str(room['anchor_id']) != '0':
                same = self.connection.execute('''SELECT id,web_rid FROM streamers s WHERE anchor_id=?
                    ORDER BY removed,EXISTS(SELECT 1 FROM gifts g WHERE g.streamer_id=s.id) DESC,created_at,rowid LIMIT 1''',
                    (str(room['anchor_id']),)).fetchone()
                if same:
                    # Keep the internal identity, order, scope and history. A newly
                    # verified entrance can repair an obsolete manual address.
                    self.connection.execute('UPDATE streamers SET nickname=?,avatar=?,removed=0,enabled=1 WHERE id=?',
                        (room['nickname'],room.get('avatar',''),same['id']))
                    if not existing or existing['id'] == same['id']:
                        self.connection.execute('UPDATE streamers SET web_rid=?,url=? WHERE id=?',
                            (room['web_rid'],room['url'],same['id']))
                    self.invalidate_summaries(same['id'])
                    return same['id']
            identifier = existing[0] if existing else uuid.uuid4().hex
            self.connection.execute("""INSERT INTO streamers(id,web_rid,anchor_id,nickname,avatar,url,created_at,gift_enabled)
                VALUES (?,?,?,?,?,?,?,0) ON CONFLICT(web_rid) DO UPDATE SET anchor_id=excluded.anchor_id,
                nickname=excluded.nickname,avatar=excluded.avatar,url=excluded.url,removed=0,enabled=1""",
                (identifier, room["web_rid"], room["anchor_id"], room["nickname"], room.get("avatar", ""), room["url"], time.time()))
            self.connection.execute('UPDATE streamers SET sort_order=(SELECT COALESCE(MAX(sort_order),-1)+1 FROM streamers) WHERE id=? AND sort_order IS NULL', (identifier,))
            self.invalidate_summaries(identifier)
            return identifier

    def duplicate_aliases(self):
        """Legacy duplicates remain intact; only one record may collect a host."""
        with self.lock:
            rows=self.connection.execute('''SELECT id,anchor_id FROM streamers s WHERE removed=0
                ORDER BY EXISTS(SELECT 1 FROM gifts g WHERE g.streamer_id=s.id) DESC,created_at,rowid''').fetchall()
        originals={};aliases={}
        for row in rows:
            anchor=row['anchor_id']
            if not anchor or anchor=='0':continue
            if anchor in originals:aliases[row['id']]=originals[anchor]
            else:originals[anchor]=row['id']
        return aliases

    def update_streamer(self, identifier, room):
        with self.lock, self.connection:
            previous=self.connection.execute('SELECT anchor_id FROM streamers WHERE id=?',(identifier,)).fetchone()
            self.connection.execute("UPDATE streamers SET nickname=?,avatar=?,anchor_id=? WHERE id=?", (room["nickname"], room.get("avatar", ""), room["anchor_id"], identifier))
            # Repair old share/reflow addresses only when the stable host ID agrees.
            if room.get('url') and room.get('web_rid'):
                self.connection.execute('UPDATE streamers SET url=? WHERE id=? AND web_rid=?',
                                        (room['url'],identifier,room['web_rid']))
            if previous and str(previous['anchor_id'])!=str(room['anchor_id']):self.invalidate_summaries()

    def set_enabled(self, identifier, enabled):
        with self.lock, self.connection:
            self.connection.execute('''UPDATE streamers SET gift_started_at=CASE WHEN enabled=0 AND ?=1 AND gift_enabled=1 THEN ? ELSE gift_started_at END,
                enabled=? WHERE id=? AND removed=0''',(int(enabled),time.time(),int(enabled),identifier))

    def set_gift_enabled(self,identifier,enabled):
        with self.lock,self.connection:
            if not self.connection.execute('SELECT 1 FROM streamers WHERE id=? AND removed=0',(identifier,)).fetchone():
                raise ValueError('主播不存在，请刷新列表')
            self.connection.execute('''UPDATE streamers SET gift_started_at=CASE WHEN gift_enabled=0 AND ?=1 THEN ? ELSE gift_started_at END,
                gift_enabled=? WHERE id=?''',(int(enabled),time.time(),int(enabled),identifier))

    def set_groups(self, identifiers, group):
        group=group.strip()
        if len(group)>40:raise ValueError('分组名称最多40字')
        with self.lock,self.connection:
            current={r['id'] for r in self.streamers()}
            if not identifiers or len(set(identifiers))!=len(identifiers) or not set(identifiers)<=current:raise ValueError('主播列表已变化，请刷新')
            if group and group not in self.setting('monitor_groups',[]):
                self._write_setting('monitor_groups',sorted(set(self.monitor_groups())|{group}))
            self.connection.executemany('UPDATE streamers SET group_name=? WHERE id=?',[(group,i) for i in identifiers])
            self.invalidate_summaries()

    def monitor_groups(self,rows=None):
        with self.lock:
            saved=self.setting('monitor_groups',[])
            groups={name for name in saved if isinstance(name,str) and name} if isinstance(saved,list) else set()
            groups.update(row['group_name'] for row in (self.streamers() if rows is None else rows) if row['group_name'])
            return sorted(groups,key=lambda name:(name.casefold(),name))

    def edit_monitor_group(self,action,name,replacement=''):
        name,replacement=name.strip(),replacement.strip()
        if not name or len(name)>40 or action=='rename' and (not replacement or len(replacement)>40):
            raise ValueError('分组名称须为 1～40 字')
        with self.lock,self.connection:
            groups=set(self.monitor_groups())
            if action=='create':
                if name in groups:raise ValueError('分组已存在')
                groups.add(name)
            else:
                if name not in groups:raise ValueError('分组已变化，请刷新后重试')
                if action=='rename' and replacement==name:return
                if action=='rename' and replacement in groups:raise ValueError('分组已存在')
                groups.remove(name)
                if action=='rename':groups.add(replacement)
                self.connection.execute('UPDATE streamers SET group_name=? WHERE group_name=?',
                                        (replacement if action=='rename' else '',name))
                self.invalidate_summaries()
            self._write_setting('monitor_groups',sorted(groups))

    def edit_streamer_organization(self,identifier,fields):
        values={}
        if 'group_name' in fields:values['group_name']=fields['group_name'].strip()
        if 'note' in fields:values['note']=fields['note'].strip()
        if 'favorite' in fields:values['favorite']=int(fields['favorite'])
        if 'tags' in fields:
            values['tags']=json.dumps(list(dict.fromkeys(tag.strip() for tag in fields['tags'] if tag.strip())),ensure_ascii=False)
        with self.lock,self.connection:
            if not self.connection.execute('SELECT 1 FROM streamers WHERE id=? AND removed=0',(identifier,)).fetchone():
                raise ValueError('主播已移出监控')
            if values.get('group_name') and values['group_name'] not in self.monitor_groups():
                raise ValueError('分组已变化，请重新选择')
            if values:
                self.connection.execute('UPDATE streamers SET '+', '.join(f'{key}=?' for key in values)+' WHERE id=?',
                                        (*values.values(),identifier))
                if 'group_name' in values:self.invalidate_summaries()

    def set_gift_scope(self, identifier, scope):
        if scope not in {'anchor','room'}:
            raise ValueError('不支持的礼物统计范围')
        with self.lock,self.connection:
            self.connection.execute('UPDATE streamers SET gift_scope=? WHERE id=? AND removed=0',(scope,identifier))
            self.invalidate_summaries(identifier)

    def invalidate_summaries(self,identifier=None,room_id=None):
        self.gift_revision+=1
        if identifier is None:
            self.summary_epoch+=1
            self.read_cache.clear();self.summary_cache.clear();self.summary_cutoffs.clear()
        else:
            _,identifiers = self._identity_filter(identifier)
            for item in identifiers:
                self.summary_revisions[item]=self.summary_revisions.get(item,0)+1
                self.metadata_revisions[item]=self.metadata_revisions.get(item,0)+1
            for key in list(self.summary_cache):
                if key[1] in identifiers and (key[0]!='gifts' or room_id is None or key[2]==room_id):
                    self.summary_cache.pop(key,None)
                    self.summary_cutoffs.pop(key,None)

    def invalidate_gift_metadata(self,identifier):
        _,identifiers=self._identity_filter(identifier)
        for item in identifiers:self.metadata_revisions[item]=self.metadata_revisions.get(item,0)+1
        for key in list(self.summary_cache):
            if key[0]=='today_detail' and key[1] in identifiers:
                self.summary_cache.pop(key,None);self.summary_cutoffs.pop(key,None)

    def _identity_filter(self, identifier):
        return identity_filter(self.connection, identifier)

    def _legacy_day(self,identifier):
        where,args=self._identity_filter(identifier)
        return self.connection.execute('SELECT MAX(through_day) FROM gift_legacy_days WHERE '+where,args).fetchone()[0]

    def _scope_filter(self, identifier):
        row = representative(self.connection,identifier)
        if not row or row['gift_scope'] == 'room' or not row['anchor_id']:
            return '',[]
        return " AND (recipient_id=? OR (recipient_id IS NULL AND capture_scope='anchor'))",[row['anchor_id']]

    def remove_streamer(self, identifier):
        with self.lock, self.connection:
            self.connection.execute("UPDATE streamers SET removed=1,enabled=0 WHERE id=?", (identifier,))

    def open_session(self, identifier, room_id, started_at=None):
        now = time.time()
        with self.lock, self.connection:
            self.connection.execute("INSERT INTO sessions(room_id,streamer_id,monitor_started_at,last_seen,ended_at) VALUES (?,?,?,?,NULL) ON CONFLICT(room_id) DO UPDATE SET last_seen=excluded.last_seen,ended_at=NULL", (room_id, identifier, started_at if started_at is not None else now, now))
            return self.connection.execute("SELECT monitor_started_at FROM sessions WHERE room_id=?", (room_id,)).fetchone()[0]

    def end_session(self, room_id):
        with self.lock, self.connection:
            self.connection.execute("UPDATE sessions SET ended_at=?,last_seen=? WHERE room_id=?", (time.time(), time.time(), room_id))

    def session_metrics(self, identifier, room_id):
        with self.lock:
            where, args = self._identity_filter(identifier)
            row = self.connection.execute('SELECT ' + ','.join(SESSION_METRIC_FIELDS) +
                ' FROM sessions WHERE room_id=? AND ' + where, [str(room_id), *args]).fetchone()
            return dict(row) if row else dict.fromkeys(SESSION_METRIC_FIELDS)

    def _write_session_metrics(self, row, now):
        if not row.get('room_id'):
            return
        values = {**stored_values(row), 'room_id': str(row['room_id']), 'now': now}
        self.connection.execute('''UPDATE sessions SET last_seen=:now,
          session_likes_at=CASE WHEN :session_likes IS NOT NULL AND (session_likes IS NULL OR :session_likes>=session_likes)
            THEN MAX(COALESCE(session_likes_at,:session_likes_at),:session_likes_at) ELSE session_likes_at END,
          session_likes=CASE WHEN :session_likes IS NOT NULL AND (session_likes IS NULL OR :session_likes>=session_likes)
            THEN :session_likes ELSE session_likes END,
          monitored_online_peak_at=CASE WHEN :monitored_online_peak IS NOT NULL AND (monitored_online_peak IS NULL OR :monitored_online_peak>monitored_online_peak)
            THEN :monitored_online_peak_at ELSE monitored_online_peak_at END,
          monitored_online_peak=CASE WHEN :monitored_online_peak IS NOT NULL AND (monitored_online_peak IS NULL OR :monitored_online_peak>monitored_online_peak)
            THEN :monitored_online_peak ELSE monitored_online_peak END
          WHERE room_id=:room_id''', values)

    def save_session_metrics(self, rows):
        """Flush on pause/scene change/normal exit, never once per WS frame."""
        with self.lock, self.connection:
            now = time.time()
            for row in rows:
                self._write_session_metrics(row, now)

    def snapshot(self, row):
        self.snapshot_many([row])

    def snapshot_many(self, rows):
        """One commit per ordinary sampling tick, regardless of room count."""
        rows=[dict(row) for row in rows]
        now = time.time()
        for row in rows:
            if row.get('online_stale') or (row.get('status') and (row['status']!='live' or not row.get('online_at'))):
                row['online'] = None
            if (row.get('popularity_at') and now-row['popularity_at'] > 90) or (row.get('status') and not row.get('popularity_at')):
                row.update(popularity=None,supporters=None)
        with self.lock:
            with self.connection:
                for row in rows:
                    self.connection.execute("INSERT INTO snapshots(streamer_id,room_id,at,hour_start,popularity,supporters,supporters_display,online) VALUES (?,?,?,?,?,?,?,?)", (row["id"], row.get("room_id"), now, row.get("hour_start"), row.get("popularity"), row.get("supporters"), row.get("supporters_display"), row.get("online")))
                    self._online_sample(row,now,remember=False)
                    self._write_session_metrics(row, now)
            for row in rows:self._online_last[row['id']]=(now,row.get('online'),row.get('room_id'))
            self.snapshot_revision+=len(rows)

    def latest(self, identifier):
        with self.lock:
            where,args=self._identity_filter(identifier)
            fields = ','.join('scene.' + field for field in SESSION_METRIC_FIELDS)
            row = self.connection.execute(f'''SELECT recent.*,{fields} FROM
                (SELECT * FROM snapshots WHERE {where} ORDER BY at DESC,id DESC LIMIT 1) recent
                LEFT JOIN sessions scene ON scene.room_id=recent.room_id''', args).fetchone()
            return dict(row) if row else None

    def latest_many(self, identifiers):
        """Last saved sample per inactive row, including retained identity aliases."""
        ids = list(dict.fromkeys(identifiers))
        if not ids:
            return {}
        fields = ','.join('scene.' + field for field in SESSION_METRIC_FIELDS)
        # Seek one row per alias using snapshot_streamer_time. Ranking the entire
        # seven-day history on each refresh would defeat the batching gain.
        query = f"""
            WITH requested AS MATERIALIZED (SELECT value AS owner FROM json_each(?)),
            targets(owner, alias) AS (
                SELECT owner, owner FROM requested
                UNION ALL
                SELECT r.owner, a.id FROM requested r
                CROSS JOIN streamers s ON s.id = r.owner
                CROSS JOIN streamers a ON a.anchor_id = s.anchor_id AND a.id != s.id
                WHERE s.anchor_id NOT IN ('', '0')
            )
            SELECT t.owner, recent.*, {fields}
            FROM targets t CROSS JOIN snapshots recent ON recent.id = (
                SELECT id FROM snapshots WHERE streamer_id = t.alias
                ORDER BY at DESC, id DESC LIMIT 1
            )
            LEFT JOIN sessions scene ON scene.room_id = recent.room_id
        """
        with self.lock:
            candidates = self.connection.execute(query, (json.dumps(ids),)).fetchall()
        result = {}
        for candidate in candidates:
            owner = candidate['owner']
            before = result.get(owner)
            if before is None or (candidate['at'], candidate['id']) > (before['at'], before['id']):
                row = dict(candidate)
                del row['owner']
                result[owner] = row
        return result

    def gift(self, identifier, room_id, message, payload_id, monitor_since, anchor_id, scope='anchor',intent_since=None,*,project=False):
        self._gift_result.pack=None
        self._gift_result.reason=None
        self._gift_result.allocation_day=None
        if gift_rejection(message,room_id,monitor_since,anchor_id,scope):return 0
        try:
            created=sent_time(message,time.time())
            if created and created<retention_cutoff():return 0
            quantity,count_source=gift_counter(message)
            if not (message.gift_id or message.gift.id):raise UnreliableGift('gift_id_missing')
            if message.gift.is_set('diamond_count') and message.gift.diamond_count<0:raise UnreliableGift('invalid_gift_price')
            return self._store_gift(identifier,room_id,message,payload_id,monitor_since,anchor_id,scope,created,quantity,count_source,intent_since,project=project)
        except UnreliableGift as error:
            self._gift_result.reason=str(error)
            self.record_gift_issue(identifier,room_id,str(error))
            return 0

    def last_gift_error(self):
        return getattr(self._gift_result,'reason',None)

    def last_gift_pack(self):
        return getattr(self._gift_result, 'pack', None)

    def last_gift_allocation_day(self):
        return getattr(self._gift_result,'allocation_day',None)

    def record_gift_issue(self,identifier,room_id,reason):
        from .reporting import day_key
        now=time.time()
        with self.lock,self.connection:
            changed=self.connection.execute('INSERT OR IGNORE INTO gift_review_days VALUES(?,?,?,?,?)',
                (identifier,day_key(now),str(room_id),reason,now)).rowcount
            if changed:self.invalidate_summaries(identifier)

    def review_info(self,identifier,first=None,last=None,room_id=None):
        where,args=self._identity_filter(identifier)
        if first:where+=' AND day>=?';args.append(first)
        if last:where+=' AND day<?';args.append(last)
        if room_id is not None:where+=' AND room_id=?';args.append(str(room_id))
        return [r[0] for r in self.connection.execute('SELECT DISTINCT reason FROM gift_review_days WHERE '+where+' ORDER BY reason',args)]

    def _review_totals(self,totals,identifier,room_id=None,day=None):
        from .reporting import day_key
        first=day or day_key(retention_cutoff())
        last=(date.fromisoformat(day)+timedelta(days=1)).isoformat() if day else None
        reasons=self.review_info(identifier,first,last,room_id)
        return {**totals,'review_reasons':reasons,'counts_need_review':bool(totals.get('counts_need_review') or reasons)}

    def _review_records(self,records,identifier):
        from .reporting import day_key
        where,args=self._identity_filter(identifier)
        affected={(r[0],r[1]) for r in self.connection.execute('SELECT day,room_id FROM gift_review_days WHERE '+where,args)}
        return [{**dict(r),'counts_need_review':bool(r['accounting_version']<2 or (day_key(r['observed_at']),r['room_id']) in affected)} for r in records]

    def _store_gift(self, identifier, room_id, message, payload_id, monitor_since, anchor_id, scope, created, quantity, count_source,intent_since=None,*,project=False):
        data=describe(message,self.salt,payload_id)
        if quantity>1 and (not message.group_id or not data.sender_key):
            self.record_gift_issue(identifier,room_id,'gift_identity_incomplete')
        now = time.time()
        with self.lock, self.connection:
            key,previous,aliases=resolve_event(self.connection,str(room_id),data.gift_id,data.sender_key,data.recipient,message.group_id,
                [data.msg_id]+([str(message.common.msg_id)] if message.common.msg_id else []))
            adjusted=legacy_counter(self,identifier,room_id,message,data.msg_id,key,previous,quantity,count_source,created,now,intent_since,monitor_since,scope)
            if adjusted is None:
                link_event(self.connection,aliases,key)
                return 0
            quantity,count_source=adjusted
            before = previous['quantity'] if previous else 0
            metadata_update=bool(previous and metadata_changed(previous,data,message.group_id))
            if previous:
                # Equal combo quantity can still provide metadata missing earlier.
                if quantity <= before and not metadata_update:
                    link_event(self.connection,aliases,key)
                    return 0
            self.connection.execute("""INSERT INTO gifts(event_key,streamer_id,room_id,gift_id,gift_name,icon,
                sender_key,quantity,observed_at,updated_at,sender_name,sender_level,unit_diamonds,sent_at,recipient_id,recipient_name,capture_scope)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_key) DO UPDATE SET
                quantity=MAX(gifts.quantity,excluded.quantity),
                updated_at=CASE WHEN excluded.quantity>gifts.quantity THEN excluded.updated_at ELSE gifts.updated_at END,
                sender_name=COALESCE(excluded.sender_name,gifts.sender_name),
                sender_level=COALESCE(excluded.sender_level,gifts.sender_level),
                sender_key=COALESCE(gifts.sender_key,excluded.sender_key),
                unit_diamonds=COALESCE(gifts.unit_diamonds,excluded.unit_diamonds),
                recipient_id=COALESCE(gifts.recipient_id,excluded.recipient_id),
                recipient_name=COALESCE(gifts.recipient_name,excluded.recipient_name)""",
                (key, identifier, room_id, data.gift_id, data.name, data.icon, data.sender_key, quantity, now, now,
                 data.sender_name, data.sender_level, data.price, created or None,data.recipient,data.recipient_name,scope))
            stored=dict(self.connection.execute('SELECT * FROM gifts WHERE event_key=?',(key,)).fetchone())
            if not previous or stored['accounting_version']==2:
                self.connection.execute('''UPDATE gifts SET accounting_version=?,raw_group_id=?,count_source=?,raw_repeat_count=?,
                    raw_combo_count=?,raw_group_count=?,raw_total_count=?,raw_repeat_end=? WHERE event_key=?''',(*gift_evidence(message,count_source),key))
            if self._rollup_gift(stored,created or now):self.invalidate_summaries(identifier,room_id)
            elif previous and previous['sender_key']!=stored['sender_key']:self.invalidate_summaries(identifier,room_id)
            elif metadata_update:self.invalidate_gift_metadata(identifier)
            link_event(self.connection,aliases,key)
            delta=max(0, quantity-before)
            if delta and project and anchor_id and str(anchor_id)!='0':
                self._stage_gift_minute(anchor_id,room_id,created or now,delta,stored['unit_diamonds'])
        if delta:
            from .reporting import day_key
            self._gift_result.allocation_day=day_key(created or now)
        return delta

    @read_query
    def gift_summary(self, identifier, room_id):
        with self.lock:
            cache_key=('gifts',identifier,room_id)
            if cache_key in self.summary_cache:return self.summary_cache[cache_key]
            scope,scope_args = self._scope_filter(identifier)
            where,args=self._identity_filter(identifier)
            rows = self.connection.execute(f"""SELECT gift_id,gift_name,MAX(icon) icon,SUM(quantity) quantity,
                MAX(CASE WHEN accounting_version<2 THEN 1 ELSE 0 END) counts_need_review,
                COUNT(DISTINCT sender_key) senders,MAX(updated_at) updated_at,
                SUM(CASE WHEN sender_key IS NULL THEN quantity ELSE 0 END) unknown_sender_quantity,
                MIN(unit_diamonds) min_unit_diamonds,MAX(unit_diamonds) max_unit_diamonds,
                COALESCE(SUM(quantity*unit_diamonds),0) known_diamonds,
                SUM(CASE WHEN unit_diamonds IS NULL THEN quantity ELSE 0 END) unpriced_quantity
                FROM gifts WHERE {where} AND room_id=? AND observed_at>=? {scope}
                GROUP BY gift_id,gift_name ORDER BY updated_at DESC""", [*args, room_id, retention_cutoff(),*scope_args]).fetchall()
            result=[dict(row) for row in rows]
            if self.review_info(identifier,room_id=room_id):
                for row in result:row['counts_need_review']=True
            self.summary_cache[cache_key]=result
            return result

    @read_query
    def detail(self, identifier, hours, room_id=None, include_points=True, include_senders=True):
        since = max(time.time() - hours * 3600, retention_cutoff())
        with self.lock:
            where,args=self._identity_filter(identifier)
            points = self.connection.execute(f"""SELECT at,room_id,hour_start,online,popularity,supporters FROM (
                SELECT *,ROW_NUMBER() OVER (PARTITION BY CAST(at / 30 AS INTEGER),room_id,hour_start
                ORDER BY at DESC,id DESC) AS sample FROM snapshots WHERE {where} AND at>=?
                ) WHERE sample=1 ORDER BY at""", (*args, since)).fetchall() if include_points else []
            gift_where = where+" AND observed_at>=?"
            gift_args = [*args, retention_cutoff()]
            if room_id:
                gift_where += " AND room_id=?"
                gift_args.append(room_id)
            scope,scope_args = self._scope_filter(identifier)
            gift_where += scope
            gift_args += scope_args
            recent = self.connection.execute(f"""SELECT event_key,gift_name,quantity,updated_at,observed_at,sender_name,
                sender_level,unit_diamonds,quantity*unit_diamonds total_diamonds,room_id,sent_at,recipient_name,recipient_id,capture_scope,accounting_version,count_source FROM gifts
                WHERE {gift_where} ORDER BY updated_at DESC,event_key DESC LIMIT 30""", gift_args).fetchall()
            return {"points": [dict(row) for row in points], "recent_gifts": self._review_records(recent,identifier),
                    "gifts": self.gift_summary(identifier,room_id) if room_id else [],
                    "captured_at":time.time(),"gift_totals": self._review_totals(self._gift_totals(gift_where,gift_args,include_senders),identifier,room_id)}

    @read_query
    def gift_records(self, identifier, *, room_id=None, search="", search_mode="exact", day=None, page=1, page_size=50, as_of=None, order="desc", include_senders=True, donors_only=False):
        """All retained combo groups, with a fixed insertion boundary for pagination."""
        # Wall time can repeat, even across two commits. Pin the insertion
        # frontier in the same WAL read transaction as the first page.
        now = time.time()
        stamp, sep, limit = str(now if as_of is None else as_of).partition(":")
        until = float(stamp)
        if not 0 < until <= now + 5:
            raise ValueError("Invalid history timestamp")
        if sep:
            if not limit.isdecimal() or len(limit) > 19 or int(limit) >= 2**63:
                raise ValueError("Invalid history cursor")
            last_row = int(limit)
        else:
            until = min(until, now)
            with self.lock:
                last_row = self.connection.execute("SELECT IFNULL(MAX(rowid),0) FROM gifts").fetchone()[0]
        cursor = f"{until}:{last_row}"
        since = retention_cutoff()
        if day:
            local_day = date.fromisoformat(day)
            since = max(since, datetime.combine(local_day, datetime.min.time(), SHANGHAI).timestamp())
            until = min(until, datetime.combine(local_day + timedelta(days=1), datetime.min.time(), SHANGHAI).timestamp() - .000001)
        where,args=self._identity_filter(identifier)
        where += " AND observed_at>=? AND observed_at<=? AND rowid<=?"
        args += [since, until, last_row]
        if room_id:
            where += " AND room_id=?"
            args.append(str(room_id))
        term = (search or "").strip()
        if term:
            gift_match = "instr(lower(gift_name),lower(?))>0"
            sender_match = "instr(lower(sender_name),lower(?))>0"
            if search_mode == "exact":
                where += " AND trim(gift_name)=? COLLATE NOCASE"
                args.append(term)
            elif search_mode == "gift":
                where += " AND " + gift_match
                args.append(term)
            elif search_mode == "sender":
                where += " AND " + sender_match
                args.append(term)
            elif search_mode == "either":
                where += f" AND ({gift_match} OR {sender_match})"
                args.extend((term, term))
            else:
                raise ValueError("无效搜索范围")
        direction = "ASC" if order == "asc" else "DESC"
        with self.lock:
            scope,scope_args = self._scope_filter(identifier)
            where += scope
            args += scope_args
            if donors_only:return {'top_senders':self._top_senders(where,args)}
            total = self.connection.execute(f"SELECT COUNT(*) FROM gifts WHERE {where}", args).fetchone()[0]
            records = self.connection.execute(f"""SELECT event_key,room_id,gift_id,gift_name,quantity,observed_at,
                updated_at,sent_at,sender_name,sender_level,unit_diamonds,quantity*unit_diamonds total_diamonds,recipient_name,recipient_id,capture_scope,accounting_version,count_source
                FROM gifts WHERE {where} ORDER BY observed_at {direction},event_key {direction} LIMIT ? OFFSET ?""",
                [*args, page_size, (page - 1) * page_size]).fetchall()
            totals = self._gift_totals(where, args,include_senders)
            return {"items": self._review_records(records,identifier), "total": total, "page": page, "page_size": page_size,'date_basis':'first_observed',
                    "pages": max(1, (total + page_size - 1) // page_size), "as_of": cursor,
                    "from": since, "until": until, "summary": self._review_totals(totals,identifier,room_id,day)}

    def _gift_totals(self, where, args,include_senders=True):
        totals = self.connection.execute(f"""SELECT COALESCE(SUM(quantity),0) quantity,
            COALESCE(MAX(CASE WHEN accounting_version<2 THEN 1 ELSE 0 END),0) counts_need_review,
            COUNT(DISTINCT sender_key) senders,COUNT(DISTINCT gift_id || ':' || gift_name) gift_types,
            COALESCE(SUM(quantity*unit_diamonds),0) known_diamonds,
            COALESCE(SUM(CASE WHEN unit_diamonds IS NULL THEN quantity ELSE 0 END),0) unpriced_quantity,
            COALESCE(SUM(CASE WHEN sender_key IS NULL THEN quantity ELSE 0 END),0) unknown_sender_quantity,
            COALESCE(SUM(CASE WHEN sender_name IS NULL THEN 1 ELSE 0 END),0) unnamed_records
            FROM gifts WHERE {where}""", args).fetchone()
        return {**dict(totals), "top_senders": self._top_senders(where,args) if include_senders else []}

    def _top_senders(self,where,args):
        donors = self.connection.execute(f"""SELECT sender_key,SUM(quantity) quantity,
            MAX(CASE WHEN accounting_version<2 THEN 1 ELSE 0 END) counts_need_review,
            COALESCE(SUM(quantity*unit_diamonds),0) known_diamonds,
            SUM(CASE WHEN unit_diamonds IS NULL THEN quantity ELSE 0 END) unpriced_quantity
            FROM gifts WHERE {where} AND sender_key IS NOT NULL
            GROUP BY sender_key ORDER BY known_diamonds DESC,quantity DESC,sender_key LIMIT 5""", args).fetchall()
        result=[]
        for raw in donors:
            latest=self.connection.execute(f'SELECT sender_name,sender_level FROM gifts WHERE {where} AND sender_key=? ORDER BY updated_at DESC,event_key DESC LIMIT 1',[*args,raw['sender_key']]).fetchone()
            result.append({**dict(raw),**dict(latest)})
        return result

    @read_query
    def gift_totals(self, identifier, room_id):
        with self.lock:
            scope,args = self._scope_filter(identifier)
            where,identifiers=self._identity_filter(identifier)
            return self._review_totals(self._gift_totals(where+' AND room_id=? AND observed_at>=?'+scope,[*identifiers,room_id,retention_cutoff(),*args]),identifier,room_id)

    def prune(self, timestamp=None):
        cutoff = retention_cutoff(timestamp)
        with self.lock, self.connection:
            self._archive_expiring_audience_senders(cutoff)
            before=self.connection.total_changes
            self.connection.execute('DELETE FROM gift_event_links WHERE event_key IN (SELECT event_key FROM gifts WHERE observed_at<?)',(cutoff,))
            self.connection.execute('DELETE FROM rollup_parts WHERE event_key IN (SELECT event_key FROM gifts WHERE observed_at<?)',(cutoff,))
            self.connection.execute('DELETE FROM rollup_events WHERE event_key IN (SELECT event_key FROM gifts WHERE observed_at<?)',(cutoff,))
            self.connection.execute("DELETE FROM snapshots WHERE at<?", (cutoff,))
            self.connection.execute("DELETE FROM gifts WHERE observed_at<?", (cutoff,))
            self.connection.execute("DELETE FROM sessions WHERE last_seen<?", (cutoff,))
            self.connection.execute('DELETE FROM capture_events WHERE end_at IS NOT NULL AND end_at<?',(cutoff,))
            self.connection.execute('DELETE FROM gift_counter_baselines WHERE at<?',(cutoff,))
            if self.connection.total_changes!=before:self.invalidate_summaries()
            self.connection.execute('UPDATE audience_maintenance SET last_prune_at=? WHERE id=1',
                                    (time.time() if timestamp is None else timestamp,))
            from .chat_board import prune as prune_chat
            prune_chat(self.connection,time.time() if timestamp is None else timestamp)
            from .entry_board import prune as prune_entry
            prune_entry(self.connection,time.time() if timestamp is None else timestamp)
            from .profile_board import prune as prune_profile
            prune_profile(self.connection,time.time() if timestamp is None else timestamp)
        return cutoff

    def close(self):
        self.readers.close()
        with self.lock:
            try:
                self.commit_gift_minutes()
                self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                self.connection.close()
