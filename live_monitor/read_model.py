"""Bounded WAL readers with per-request snapshots and small revision caches."""
from collections import OrderedDict
from contextlib import contextmanager
import copy
from functools import wraps
import sqlite3
import threading
import time


class RecentPages:
    """Keep only a handful of read-only pages in memory, never a full export.

    Callers verify the anchor against a pinned read, and include its observation
    revision, enabled state, dates, requested scope and filters in every key.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._rows = OrderedDict()

    def get(self, key):
        if key is not None:
            with self._lock:
                item = self._rows.get(key)
                if item is not None:
                    if time.monotonic() < item[0]:
                        self._rows.move_to_end(key)
                        return item[1]
                    del self._rows[key]
        return None

    def keep(self, key, page):
        if key is not None:
            with self._lock:
                self._rows[key] = (time.monotonic()+12, page)
                self._rows.move_to_end(key)
                while len(self._rows) > 5:
                    self._rows.popitem(last=False)
        return page


class ReaderPool:
    def __init__(self, path, limit=2):
        self.path=path.resolve();self.limit=limit;self.slots=threading.BoundedSemaphore(limit)
        self.condition=threading.Condition();self.active=set();self.closed=False
        self.trace_callback=None
        self.created=0;self.statements=0;self.cache_hits=0;self.cache_misses=0

    def _trace(self,statement):
        self.statements+=1
        if self.trace_callback:self.trace_callback(statement)

    def statistics(self):
        with self.condition:return {'connections_open':len(self.active),'connections_created':self.created,
            'active':len(self.active),'statements':self.statements,
            'cache_hits':self.cache_hits,'cache_misses':self.cache_misses,'limit':self.limit}

    @contextmanager
    def snapshot(self):
        if not self.slots.acquire(timeout=15):raise RuntimeError('查询繁忙，请稍后重试')
        connection=None
        try:
            with self.condition:
                if self.closed:raise RuntimeError('数据库正在关闭')
                connection=sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True,check_same_thread=False,timeout=10)
                connection.row_factory=sqlite3.Row
                connection.set_trace_callback(self._trace);self.created+=1
                connection.execute('PRAGMA query_only=ON')
                self.active.add(connection)
            deadline=time.monotonic()+15
            connection.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
            connection.execute('BEGIN')
            yield connection
        finally:
            if connection:
                connection.close()
                with self.condition:self.active.discard(connection);self.condition.notify_all()
            self.slots.release()

    def close(self):
        with self.condition:
            self.closed=True
            for connection in self.active:connection.interrupt()
            while self.active:self.condition.wait(.1)


def summary_token(database,identifier,metadata=False):
    token=(database.summary_epoch,database.summary_revisions.get(identifier,0))
    return (*token,database.metadata_revisions.get(identifier,0)) if metadata else token


def read_facade(database,connection):
    reader=copy.copy(database)
    reader.connection=connection;reader.lock=threading.RLock();reader._reading=True;reader.summary_cache={}
    return reader


def daily_views_query(function):
    """Batch misses in the existing per-identity summary cache and WAL reader."""
    @wraps(function)
    def query(self,identifiers,now=None):
        if getattr(self,'_reading',False):return function(self,identifiers,now)
        from .database import retention_cutoff
        from .reporting import day_key
        ids=list(dict.fromkeys(identifiers));day=day_key(time.time() if now is None else now)
        cutoff=retention_cutoff();found={};missing=[];tokens={}
        with self.lock:
            for identifier in ids:
                key=('today_view',identifier,day);tokens[identifier]=summary_token(self,identifier)
                if key in self.summary_cache and self.summary_cutoffs.get(key)==cutoff:
                    found[identifier]=self.summary_cache[key];self.readers.cache_hits+=1
                else:missing.append(identifier);self.readers.cache_misses+=1
        if missing:
            with self.readers.snapshot() as connection:
                result=function(read_facade(self,connection),missing,now)
            with self.lock:
                for identifier,value in result.items():
                    if summary_token(self,identifier)==tokens[identifier]:
                        key=('today_view',identifier,day);self.summary_cache[key]=value;self.summary_cutoffs[key]=cutoff
            found.update(result)
        return {identifier:found[identifier] for identifier in ids}
    return query


def read_query(function):
    """Delegate an existing query to a short-lived read facade, never the writer lock."""
    @wraps(function)
    def query(self,*args,**kwargs):
        if getattr(self,'_reading',False):return function(self,*args,**kwargs)
        from .database import retention_cutoff
        from .reporting import day_key
        name=function.__name__;now=time.time()
        if name=='gift_summary':key=('gifts',args[0],args[1]);cache=self.summary_cache
        elif name=='today_totals':key=('today',args[0],day_key(kwargs.get('now') or (args[1] if len(args)>1 else now)));cache=self.summary_cache
        elif name=='today_detail':
            key=('today_detail',args[0],day_key(kwargs.get('now') or now),bool(kwargs.get('include_senders',False)));cache=self.summary_cache
        else:
            key=(name,repr(args),repr(sorted(kwargs.items())),retention_cutoff(),int(now//5))
            cache=self.read_cache
        with self.lock:
            def current_token():
                if name=='trends':return self.snapshot_revision
                if name in {'gift_summary','today_totals'}:return summary_token(self,args[0])
                if name in {'detail','gift_records','today_detail'}:
                    value=summary_token(self,args[0],metadata=True)
                    if name=='detail' and kwargs.get('include_points',args[3] if len(args)>3 else True):
                        return (*value,self.snapshot_revision)
                    return value
                return self.gift_revision,self.snapshot_revision,self.connection.total_changes
            token=current_token()
            if cache is self.summary_cache:
                if key in cache and self.summary_cutoffs.get(key)==retention_cutoff():self.readers.cache_hits+=1;return cache[key]
            elif key in cache and cache[key][0]==token:self.readers.cache_hits+=1;return cache[key][1]
            self.readers.cache_misses+=1
        with self.readers.snapshot() as connection:
            reader=read_facade(self,connection)
            if name=='today_detail':
                # Reserve a reader before taking the writer lock. Pin a real WAL
                # snapshot under the lock, then do all heavy reads after release.
                view_key=('today_view',*key[1:3])
                with self.lock:
                    if view_key in self.summary_cache and self.summary_cutoffs.get(view_key)==retention_cutoff():
                        connection.execute('SELECT 1 FROM streamers WHERE id=?',(args[0],)).fetchone()
                        reader.summary_cache[view_key]=self.summary_cache[view_key]
            result=function(reader,*args,**kwargs)
        with self.lock:
            if token==current_token():
                if cache is self.summary_cache:cache[key]=result;self.summary_cutoffs[key]=retention_cutoff()
                else:
                    for old in list(cache):
                        if old[-1]<int(now//5)-1:cache.pop(old,None)
                    if len(cache)>32:cache.clear()
                    cache[key]=(token,result)
        return result
    return query
