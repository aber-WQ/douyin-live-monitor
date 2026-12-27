import asyncio
from contextlib import asynccontextmanager,suppress
import logging
import secrets
import time
import math
import os
import sys
import sqlite3
import threading
import requests
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from .pk_routes import register_pk_routes
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict

from .collector import Monitor
from .database import Database
from .paths import ASSETS, DATA, HOME, web_directory
from .state_sync import StatePublisher
from . import __version__
from .updater import UpdateError, UpdateManager, MAX_UPLOAD, HELPER_EXE, MANIFEST,safe_remove,trusted_sha256
from .backups import Backups,BackupError,ensure_restore_available,MAX_UPLOAD as BACKUP_UPLOAD
from .system_status import ResourceSampler
from .health import monitor_health
from .fans_query import FansQueries, FansQueryError
from .fan_club_rank import FanClubSnapshotCapture, fan_club_ranking, fan_club_targets, query_fan_club_rank
from .sources import RoomResolutionError


class StreamerInput(BaseModel):
    url: str = Field(min_length=1, max_length=3000)


class GuestVerificationInput(BaseModel):
    url: str = Field(default='',max_length=3000)


class FansQueryInput(BaseModel):
    target: str = Field(min_length=1, max_length=3000)
    anchor_ids: list[str] = Field(default_factory=list, max_length=5)
    anchor_text: str = Field(default='', max_length=3000)
    reference_ids: list[str] = Field(default_factory=list, max_length=5)
    query_token: str | None = Field(default=None, pattern=r'^[0-9a-f]{48}$')
    keep_context: bool = False
    start_context: bool = False


class FansCancelInput(BaseModel):
    query_token: str = Field(pattern=r'^[0-9a-f]{48}$')


class FanClubRankInput(BaseModel):
    generation: int = Field(ge=0)
    resume: bool = False


class FansAnchorInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    url: str = Field(default='', max_length=3000)
    streamer_id: str | None = Field(default=None, max_length=64)
    board: Literal['popularity', 'top100'] | None = None
    board_anchor_id: str | None = Field(default=None, pattern=r'^[1-9]\d{4,23}$')
    board_room_id: str | None = Field(default=None, pattern=r'^[1-9]\d{4,23}$')


class EnabledInput(BaseModel):
    enabled: bool


class GiftScopeInput(BaseModel):
    gift_scope: Literal['anchor','room']


class CollectionInput(BaseModel):
    max_rooms: int = Field(default=5,ge=1,le=5,strict=True)


class RankSourceInput(BaseModel):
    source: Literal['guest','account']


class ValuationInput(BaseModel):
    diamonds_per_yuan: str = Field(strict=True,max_length=20)
    platform_fee_percent: str = Field(strict=True,max_length=20)
    effective_tax_percent: str | None = Field(default=None,strict=True,max_length=20)


class OrderInput(BaseModel):
    ids: list[str] = Field(max_length=500)

class BatchInput(BaseModel):
    ids: list[str] = Field(min_length=1,max_length=500)
    action: Literal['pause','resume','group']
    group_name: str = Field(default='',max_length=40)

class MonitorGroupInput(BaseModel):
    action: Literal['create','rename','delete']
    name: str = Field(max_length=40)
    replacement: str = Field(default='',max_length=40)

LayoutKey = Annotated[str, Field(min_length=1, max_length=48, pattern=r'^[A-Za-z0-9_]+$')]
LayoutPixels = Annotated[int, Field(ge=0, le=2000, strict=True)]


class WorkbenchFiltersInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    query: str = Field(default='', max_length=240)
    group: str = Field(default='', max_length=50)
    status: LayoutKey = 'all'
    sort: LayoutKey = 'manual'
    direction: Literal['asc', 'desc'] = 'desc'


class WorkbenchLayoutInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['combined', 'focus', 'boards']
    columns: list[LayoutKey] = Field(max_length=80)
    order: list[LayoutKey] = Field(max_length=80)
    widths: dict[LayoutKey, LayoutPixels] = Field(max_length=80)
    heights: dict[LayoutKey, LayoutPixels] = Field(max_length=12)
    collapsed: dict[LayoutKey, Annotated[bool, Field(strict=True)]] = Field(max_length=12)
    ranges: dict[LayoutKey, Literal['current_hour','15m','30m','1','6','24','168']] = Field(max_length=3)
    chartType: Literal['line', 'bar']
    split: int = Field(ge=34, le=72, strict=True)
    filters: WorkbenchFiltersInput
    chartSelection: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(default=None, max_length=500)
    compact: bool = Field(default=True, strict=True)
    theme: Literal["light","dark","system"] | None = None
    side: Literal["both","trends","ranking"] | None = None
    sideWidth: int | None = Field(default=None,ge=330,le=640)


class WorkbenchSettingsInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=0, le=2**53-2, strict=True)
    layout: WorkbenchLayoutInput
    writer: str | None = Field(default=None,pattern=r'^[0-9a-f]{32}$')
    sequence: int | None = Field(default=None,ge=1,le=2**53-2,strict=True)


class StreamerOrganizationInput(BaseModel):
    group_name: str | None = Field(default=None,max_length=40)
    favorite: bool | None = Field(default=None,strict=True)
    note: str | None = Field(default=None,max_length=240)
    tags: list[Annotated[str,Field(max_length=24)]] | None = Field(default=None,max_length=12)

class ClearReportsInput(BaseModel):
    before: str = Field(min_length=10,max_length=10)


Limit = Annotated[int,Field(ge=0,le=100000000000,strict=True)]


class WatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    sound: bool = False
    live: bool = True
    pk: bool = True
    stale: bool = True
    online: Limit = 0
    swing: Limit = 0
    supporters: Limit = 0
    popularity: Limit = 0
    rank: int = Field(default=0,ge=0,le=100)
    score: Limit = 0
    gift: Limit = 0
    keyword: str = Field(default="",max_length=40)
    mentions: int = Field(default=0,ge=0,le=10000)
    cooldown: int = Field(default=60,ge=10,le=3600)


class ComparisonInput(BaseModel):
    block: Literal[0,1,2,3] | None = None
    ids: list[Annotated[str,Field(min_length=1,max_length=128)]] = Field(min_length=1,max_length=20)
    days: Literal[7, 30, 90] = 30
    minutes: Literal[0, 15, 30, 60] = 0
    period: Literal["all","0","1","2","3"] = "all"


class ChatQuery(BaseModel):
    view: Literal["classic","frequency","people","speakers","daily","lookup"] = "classic"
    speaker_id: str | None = Field(default=None,pattern=r"^[1-9][0-9]{0,19}$")
    start_day: str | None = Field(default=None,pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    end_day: str | None = Field(default=None,pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    room_id: str | None = Field(default=None, pattern=r"^[0-9]{1,32}$")
    speakers_for: str | None = Field(default=None, min_length=1, max_length=4096)
    query: str = Field(default="", max_length=128)
    page: int = Field(default=1, ge=1, le=1_000_000)


class EntryQuery(BaseModel):
    start_day: str | None = Field(default=None,pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    end_day: str | None = Field(default=None,pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    room_id: str | None = Field(default=None, pattern=r"^[0-9]{1,32}$")
    query: str = Field(default="", max_length=128)
    page: int = Field(default=1, ge=1, le=1_000_000)


class EntryFilters(EntryQuery):
    include_bodies: bool = True
    club_level: int | None = Field(default=None, ge=1)
    club_state: Literal["lit","unlit","none","unknown"] | None = None
    wealth: str | None = Field(default=None, max_length=16)


class ProfileQuery(EntryQuery):
    kind: str | None = Field(default=None,max_length=32)
    view: Literal["people", "events", "engagement"] = "people"


GiftSearchMode = Literal["exact", "gift", "sender", "either"]


class UpdateInput(BaseModel):
    job_id: str = Field(pattern=r'^[0-9a-f]{32}$')


def board_read_error(error):
    if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
        return HTTPException(503, "本地查询超时，请缩小日期范围或选择单场重试")
    if getattr(error, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return HTTPException(503, "本地数据库正忙，请稍后重试")
    raise error


def create_app(data_directory=DATA, port=8765):
    token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app):
        app.state.db = Database(data_directory)
        app.state.monitor = Monitor(app.state.db)
        app.state.publisher = StatePublisher(app.state.monitor, app.state.db)
        app.state.backups=Backups(data_directory)
        app.state.resources=ResourceSampler(data_directory)
        app.state.fans_queries=FansQueries(app.state.db)
        public = getattr(app.state.monitor, 'public', None)
        club_capture = FanClubSnapshotCapture(app.state.monitor, app.state.fans_queries.references) if public else None
        app.state.updater = UpdateManager(HOME, data_directory, __version__,
            supported=bool(getattr(sys,'frozen',False) and (HOME/HELPER_EXE).is_file() and (HOME/MANIFEST).is_file()),port=port)
        from .operations import TaskHealth
        jobs=getattr(app.state.monitor,'operations',None) or TaskHealth()
        async def update_maintenance():
            next_update = time.monotonic() + 300
            while True:
                await asyncio.sleep(10)
                jobs.call('fans maintenance',app.state.fans_queries.maintenance)
                if club_capture is not None:
                    jobs.call('club snapshots',club_capture.schedule,public.pool)
                if time.monotonic() >= next_update:
                    next_update = time.monotonic() + 300
                    if app.state.updater.supported:
                        try:
                            await asyncio.to_thread(app.state.updater.maintenance)
                        except Exception:
                            logging.getLogger(__name__).exception('Update maintenance failed')
        maintenance = asyncio.create_task(update_maintenance())
        try:
            yield
        finally:
            maintenance.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await maintenance
            finally:
                try:
                    app.state.fans_queries.close()
                finally:
                    try:
                        await asyncio.to_thread(app.state.monitor.stop)
                    finally:
                        app.state.db.close()

    app = FastAPI(title="抖音直播监控", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.shutdown_callback = None
    app.state.restoring=False
    app.state.maintenance_lock=threading.RLock()

    @app.middleware("http")
    async def protect_local_api(request: Request, call_next):
        if app.state.restoring and request.method not in {'GET','HEAD','OPTIONS'}:return JSONResponse({'detail':'正在还原，请等待软件重新连接'},status_code=409)
        host = request.url.hostname
        if host not in {"127.0.0.1", "localhost"}:
            return JSONResponse({"detail": "仅允许本机访问"}, status_code=403)
        if request.url.path.startswith("/api"):
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "请求来源不匹配"}, status_code=403)
            if request.method not in {"GET", "HEAD", "OPTIONS"} and not secrets.compare_digest(request.headers.get("x-app-token", ""), token):
                return JSONResponse({"detail": "页面会话已更新，请刷新页面"}, status_code=403)
            streamed_upload=request.url.path in {'/api/update/package','/api/backups/import-restore'}
            if request.method not in {'GET','HEAD','OPTIONS'} and not streamed_upload:
                maximum=64*1024
                try:
                    if int(request.headers.get('content-length','0'))>maximum:
                        return JSONResponse({'detail':'请求内容超过64KB限制'},status_code=413)
                    blocks=[];size=0
                    async with asyncio.timeout(10):
                        async for block in request.stream():
                            size+=len(block)
                            if size>maximum:return JSONResponse({'detail':'请求内容超过64KB限制'},status_code=413)
                            blocks.append(block)
                    request._body=b''.join(blocks)
                except ValueError:return JSONResponse({'detail':'请求长度无效'},status_code=400)
                except TimeoutError:return JSONResponse({'detail':'请求发送超时，请重试'},status_code=408)
        response = await call_next(request)
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        response.headers['Referrer-Policy']='no-referrer'
        return response

    @app.get("/api/health")
    def health():
        import hashlib
        return {"application": "douyin-monitor", "version": __version__, "pid":os.getpid(), "data_id": hashlib.sha256(str(data_directory).encode()).hexdigest()[:16]}

    @app.get("/api/bootstrap")
    def bootstrap():
        return {"token": token, "version":__version__, **app.state.monitor.view(),
                'workbench_settings':app.state.db.workbench_settings()}

    @app.get("/api/state")
    def state():
        return app.state.monitor.view()

    @app.get('/api/diagnostics')
    def diagnostics(client_version: str|None=Query(default=None,max_length=20,pattern=r'^\d+\.\d+\.\d+(?:\.\d+)?$')):
        report=app.state.monitor.diagnostics_report()
        report['update']=app.state.updater.diagnostics()
        report.setdefault('runtime',{}).update(server_port=port,client_build_version=client_version,
            client_build_matches_backend=(client_version==__version__) if client_version else None)
        report['resources']=app.state.resources.view()
        report['queries']=app.state.db.readers.statistics()
        from .signing import signer
        report['signing']=signer.statistics()
        report['login_browser']=app.state.monitor.auth.browser_statistics()
        return report

    @app.get('/api/system')
    def system_status():return app.state.resources.view()

    @app.get('/api/monitor-health')
    def monitor_health_detail():
        return monitor_health(app.state.monitor, app.state.resources)

    @app.get('/api/audience/{identifier}')
    def audience(identifier: str, room_id: str | None=Query(default=None,max_length=32),
                 before: float | None=Query(default=None,gt=0,lt=1e11),
                 before_room: str | None=Query(default=None,max_length=32),
                 before_day: str | None=Query(default=None,pattern=r'^\d{4}-\d{2}-\d{2}$'),
                 before_followers: str | None=Query(default=None,pattern=r'^\d{4}-\d{2}-\d{2}$')):
        result = app.state.db.audience_detail(identifier, room_id, before, before_room, before_day,
                                              before_followers=before_followers)
        if result is None:
            raise HTTPException(404, '找不到主播数据')
        return result

    @app.get('/api/audience/{identifier}/intervals')
    def audience_intervals(identifier:str,room_id:str=Query(min_length=1,max_length=32),
                           start:float=Query(ge=0,lt=1e11),end:float=Query(gt=0,lt=1e11),
                           limit:int=Query(default=60,ge=1,le=120)):
        if start>=end:
            raise HTTPException(422,'时间范围无效')
        result=app.state.db.audience_intervals(identifier,room_id,start,end,limit)
        if result is None:
            raise HTTPException(404,'找不到主播数据')
        return result

    @app.get('/api/analysis/anchors')
    def analysis_anchors():
        return app.state.db.analysis_anchors()

    @app.get('/api/analysis/{identifier}/sessions')
    def analysis_sessions(identifier:str,before:float|None=Query(default=None,gt=0,lt=1e11),
                          before_room:str|None=Query(default=None,max_length=32)):
        try:return app.state.db.analysis_sessions(identifier,before,before_room)
        except ValueError as error:raise HTTPException(404,str(error)) from None

    @app.get('/api/analysis/{identifier}')
    def analyze_stream(identifier:str,room_id:str=Query(min_length=1,max_length=32),
                       start:float|None=Query(default=None,ge=0,lt=1e11),
                       end:float|None=Query(default=None,gt=0,lt=1e11),
                       battle_id:str|None=Query(default=None,max_length=32)):
        try:result=app.state.db.analyze_stream(identifier,room_id,start,end,battle_id)
        except ValueError as error:raise HTTPException(422,str(error)) from None
        if result is None:raise HTTPException(404,'找不到此主播的场次')
        return result

    async def fans_job(request, operation, *args, **kwargs):
        cancelled=threading.Event()
        job=asyncio.create_task(asyncio.to_thread(operation, *args, cancelled=cancelled.is_set, **kwargs))
        try:
            while not job.done():
                await asyncio.wait({job},timeout=.25)
                if await request.is_disconnected():
                    cancelled.set()
            result = await job
            if cancelled.is_set() or await request.is_disconnected():
                if isinstance(result, dict) and result.get('query_token'):
                    app.state.fans_queries.cancel_context(result['query_token'])
            return result
        except FansQueryError as error:
            raise HTTPException(error.status,{'code':error.code,'message':str(error)}) from None
        finally:
            cancelled.set()

    @app.get('/api/fans/anchors')
    def fans_anchors():
        try:
            return {'items': app.state.fans_queries.references()}
        except FansQueryError as error:
            raise HTTPException(error.status, {'code':error.code, 'message':str(error)}) from None

    def ranking_targets():
        try:
            return fan_club_targets(app.state.db.streamers(), app.state.fans_queries.references(with_urls=True))
        except FansQueryError as error:
            raise HTTPException(error.status, {'code':error.code, 'message':str(error)}) from None

    @app.get('/api/watch-rules')
    def watch_rules():
        return WatchInput(**app.state.monitor.signals.config)

    @app.put('/api/watch-rules')
    def set_watch_rules(body: WatchInput):
        body.keyword=body.keyword.strip()
        app.state.monitor.signals.configure(body.model_dump())
        return body

    @app.post('/api/performance')
    def performance(body: ComparisonInput):
        from .performance import compare
        with app.state.db.readers.snapshot() as c:
            return compare(c,body.ids,body.minutes,body.days,body.period,body.block)

    @app.get('/api/fans/history/{anchor}')
    def club_history(anchor:str,days:Literal["7","30"]="30"):
        from .performance import club_days
        if anchor not in ranking_targets():raise HTTPException(404,"主播不在当前排行中")
        with app.state.db.readers.snapshot() as c:
            return club_days(c,anchor,int(days))

    @app.get('/api/fans/club-ranking')
    def club_ranking():
        monitor = app.state.monitor
        generation = monitor.auth.status()['generation']
        return fan_club_ranking(monitor, ranking_targets(), generation)

    @app.post('/api/fans/club-ranking/{anchor}')
    def refresh_club_rank(anchor: str, value: FanClubRankInput):
        target = ranking_targets().get(anchor)
        if target is None:raise HTTPException(404, '该主播已不在监控列表或灯牌主播库')
        try:
            return query_fan_club_rank(app.state.monitor, target, value.generation, resume=value.resume)
        except RoomResolutionError as error:
            if error.code=='account_http_unavailable':
                raise HTTPException(403, '请先登录抖音账号，再刷新点亮排行') from None
            status = 429 if error.code in {'account_http_busy','account_http_limited','fan_club_access_denied'} else 409
            raise HTTPException(status, str(error)) from None
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else 502
            if status in {401,403,429}:
                raise HTTPException(status, '平台当前限制账号查询，已暂停刷新') from None
            raise HTTPException(502, '平台查询暂时不可用，请稍后再试') from None
        except (ValueError, requests.RequestException, RuntimeError):
            raise HTTPException(502, '暂时无法刷新排行，请稍后重试') from None

    @app.post('/api/fans/anchors')
    async def add_fans_anchor(value: FansAnchorInput, request: Request):
        selectors = int(bool(value.url.strip())) + int(value.streamer_id is not None) + int(value.board is not None)
        if selectors != 1 or (not value.board and (value.board_anchor_id or value.board_room_id)):
            raise HTTPException(400, '请选择一种可核验的主播来源')
        if value.streamer_id is not None:
            return await fans_job(request, app.state.fans_queries.add_monitor_reference, value.streamer_id)
        if value.board:
            if bool(value.board_anchor_id) == bool(value.board_room_id):
                raise HTTPException(400, '请重新选择榜单主播')
            monitor = app.state.monitor
            with monitor.lock:
                rows = [dict(r) for r in monitor.boards.get(value.board, [])
                        if (value.board_anchor_id and r.get('anchor_id') == value.board_anchor_id)
                        or (value.board_room_id and r.get('room_id') == value.board_room_id)]
            if len(rows) != 1:
                raise HTTPException(409, '榜单主播已变化，请刷新后重试')
            return await fans_job(request, app.state.fans_queries.add_board_reference, rows[0])
        return await fans_job(request, app.state.fans_queries.add_reference, value.url)

    @app.delete('/api/fans/anchors/{identifier}')
    def remove_fans_anchor(identifier: str):
        if not identifier.isdigit():
            raise HTTPException(400, '主播编号无效')
        try:
            return app.state.fans_queries.remove_reference(identifier)
        except FansQueryError as error:
            raise HTTPException(error.status, {'code':error.code, 'message':str(error)}) from None

    @app.post('/api/fans/query')
    async def query_fans(value: FansQueryInput, request: Request):
        return await fans_job(request, app.state.fans_queries.query,
            value.target, value.anchor_ids, value.anchor_text, reference_ids=value.reference_ids,
            query_token=value.query_token, keep_context=value.keep_context,
            start_context=value.start_context)

    @app.post('/api/fans/query/cancel')
    def cancel_fans_query(value: FansCancelInput):
        return app.state.fans_queries.cancel_context(value.query_token)

    @app.get('/api/backups')
    def backups():
        from .updater import read_json
        return {'items':app.state.backups.list(),'restore_result':read_json(app.state.db.directory/'restore-result.json',None)}

    @app.post('/api/backups')
    def create_backup():
        try:return app.state.backups.create()
        except (BackupError,OSError,sqlite3.Error):raise HTTPException(400,'备份未完成，请检查磁盘空间和目录权限') from None

    @app.get('/api/backups/{identifier}/download')
    def download_backup(identifier:str):
        try:path=app.state.backups.path(identifier)
        except BackupError as error:raise HTTPException(404,str(error)) from None
        return FileResponse(path,media_type='application/zip',filename='抖音监控-数据备份-'+identifier[:8]+'.zip')

    def queue_restore(identifier):
        with app.state.maintenance_lock:
            updater=app.state.updater
            if not updater.lock.acquire(blocking=False):raise BackupError('更新包正在上传或检查，请稍后还原')
            try:return prepare_restore(identifier)
            finally:updater.lock.release()

    def prepare_restore(identifier):
        if not app.state.shutdown_callback:raise BackupError('请通过main.py或便携版启动软件进行还原')
        ensure_restore_available(app.state.updater)
        result=app.state.backups.stage(identifier)
        if app.state.updater.prepared:
            prepared=app.state.updater.home/'.update-staging'/app.state.updater.prepared
            try:
                if prepared.exists():safe_remove(prepared,app.state.updater.home/'.update-staging')
            except OSError:pass
            app.state.updater.prepared=None
        app.state.restoring=True
        threading_timer(app.state.shutdown_callback)
        return result

    @app.post('/api/backups/{identifier}/restore')
    async def restore_backup(identifier:str):
        try:return await asyncio.to_thread(queue_restore,identifier)
        except BackupError as error:raise HTTPException(400,str(error)) from None

    @app.post('/api/backups/import-restore')
    async def import_backup(request:Request):
        import uuid
        identifier=uuid.uuid4().hex;path=app.state.backups.home/(identifier+'.zip')
        size=0
        try:
            with path.open('xb') as stream:
                async for block in request.stream():
                    size+=len(block)
                    if size>BACKUP_UPLOAD:raise BackupError('上传备份超过512MB限制')
                    stream.write(block)
            return await asyncio.to_thread(queue_restore,identifier)
        except Exception as error:
            path.unlink(missing_ok=True)
            raise HTTPException(400,str(error) if isinstance(error,BackupError) else '备份上传或验证失败，原数据未改动') from None

    @app.get('/api/reports')
    def reports(period: str='day',value: str | None=None,compare:bool=False):
        try:return app.state.db.reports(period,value,compare)
        except ValueError as error:raise HTTPException(400,str(error)) from None

    @app.post('/api/reports/clear')
    def clear_reports(body: ClearReportsInput):
        try:app.state.db.clear_reports(body.before)
        except ValueError as error:raise HTTPException(400,str(error)) from None
        return {'ok':True}

    @app.get('/api/interruptions')
    def interruptions(streamer_id: str | None=None,page: int=Query(default=1,ge=1,le=100000),as_of: float | None=None):
        if as_of is not None and (not math.isfinite(as_of) or as_of<=0 or as_of>time.time()+5):raise HTTPException(400,'中断记录时间边界无效')
        return app.state.db.interruptions(streamer_id,page=page,as_of=as_of)

    @app.put('/api/collection')
    async def collection_settings(body: CollectionInput):
        try:
            return await asyncio.to_thread(app.state.monitor.configure_collection,body.max_rooms)
        except (ValueError,RuntimeError) as error:
            raise HTTPException(409,str(error)) from None

    @app.put('/api/rank-source')
    @app.put('/api/http-source')
    def rank_source(body: RankSourceInput):
        return app.state.monitor.select_rank_source(body.source)

    @app.put('/api/streamers/order')
    def reorder_streamers(body: OrderInput):
        try:
            app.state.monitor.reorder(body.ids)
        except ValueError as error:
            raise HTTPException(409,str(error)) from None
        return {'ok':True}

    @app.get('/api/trends')
    def trends(ids: str = Query(default='',max_length=1000),hours: int = 1,
               window: Literal['rolling','current_hour','15m','30m','session'] = 'rolling',
               room_id: str | None = Query(default=None, max_length=32)):
        try:
            return app.state.db.trends(ids.split(',') if ids else [],hours,window,room_id)
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.get('/api/rank-trends')
    def rank_trends(ids: str = Query(default='', max_length=700),
                    hour: int | None = Query(default=None, ge=0),
                    after: int | None = Query(default=None, ge=0)):
        try:
            return app.state.db.rank_trends(tuple(ids.split(',')) if ids else (), hour, after)
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.put('/api/workbench-layout')
    def configure_workbench(body: WorkbenchSettingsInput):
        if (body.writer is None) != (body.sequence is None):
            raise HTTPException(422,'布局写入标识无效')
        return app.state.db.save_workbench_settings(body.revision,body.layout.model_dump(exclude_unset=True),body.writer,body.sequence)

    @app.put('/api/valuation')
    def configure_valuation(body: ValuationInput):
        try:return app.state.monitor.configure_valuation(body.model_dump())
        except ValueError as error:raise HTTPException(400,str(error)) from None

    @app.get('/api/update/status')
    def update_status():
        return app.state.updater.status()

    @app.post('/api/update/package')
    async def upload_update(request: Request):
        manager = app.state.updater
        try:
            expected = trusted_sha256(request.headers.get('X-Release-SHA256'))
            identifier, directory = manager.new_job()
        except UpdateError as error:
            raise HTTPException(400,str(error)) from None
        try:
            size = 0
            with (directory/'package.zip').open('xb') as stream:
                async for block in request.stream():
                    size += len(block)
                    if size > MAX_UPLOAD:
                        raise UpdateError('更新包超过 1 GB 限制')
                    stream.write(block)
        except Exception as error:
            manager.cancel_upload(identifier)
            if isinstance(error,UpdateError):
                raise HTTPException(400,str(error)) from None
            raise HTTPException(400,'更新包检查失败，请重新选择完整便携 ZIP') from None
        try:
            return await asyncio.to_thread(manager.prepare,identifier,expected_sha256=expected)
        except UpdateError as error:
            raise HTTPException(400,str(error)) from None
        except Exception:
            raise HTTPException(400,'更新包检查失败，请重新选择完整便携 ZIP') from None

    @app.post('/api/update/start')
    async def start_update(body: UpdateInput):
        def schedule():
            with app.state.maintenance_lock:
                if app.state.restoring:raise UpdateError('正在还原数据，请稍后更新')
                return app.state.updater.start(body.job_id)
        try:
            return await asyncio.to_thread(schedule)
        except UpdateError as error:
            raise HTTPException(400,str(error)) from None

    @app.post("/api/streamers")
    async def add_streamer(body: StreamerInput):
        try:
            existing = {row['id'] for row in app.state.db.streamers()}
            identifier = await asyncio.to_thread(app.state.monitor.add, body.url)
            return {"id": identifier, "already_present": identifier in existing}
        except requests.RequestException as error:
            limited=isinstance(error,requests.HTTPError) and error.response is not None and error.response.status_code in {401,403,429}
            mode=getattr(app.state.monitor,'rank_source','guest')
            label='账号' if mode=='account' else '游客'
            raise HTTPException(400,f'{label}直播资料接口访问受限，请稍后重试' if limited else f'{label}直播资料请求暂时失败，请稍后重试') from None
        except (ValueError, OSError, RuntimeError) as error:
            raise HTTPException(400, str(error)) from None
        except Exception:
            raise HTTPException(502, "读取直播间失败，请检查网络后重试") from None

    @app.post('/api/streamers/batch')
    def batch_streamers(body:BatchInput):
        monitor=app.state.monitor
        with monitor.settings_lock:
            current={r['id']:r for r in app.state.db.streamers()}
            if len(set(body.ids))!=len(body.ids) or not set(body.ids)<=set(current):raise HTTPException(409,'主播列表已变化，请刷新')
            if body.action=='group':app.state.db.set_groups(body.ids,body.group_name)
            else:
                for identifier in body.ids:
                    enabled=body.action=='resume'
                    if bool(current[identifier]['enabled'])!=enabled:monitor.set_enabled(identifier,enabled)
            monitor.cache_at=0
        return {'ok':True}

    @app.post('/api/monitor-groups')
    def edit_monitor_group(body: MonitorGroupInput):
        try:
            app.state.db.edit_monitor_group(body.action,body.name,body.replacement)
        except ValueError as error:
            raise HTTPException(409,str(error)) from None
        return {'ok':True}

    @app.patch('/api/streamers/{identifier}/organization')
    def edit_streamer_organization(identifier: str, body: StreamerOrganizationInput):
        try:
            app.state.db.edit_streamer_organization(identifier,body.model_dump(exclude_none=True))
        except ValueError as error:
            raise HTTPException(409,str(error)) from None
        return {'ok':True}

    @app.patch("/api/streamers/{identifier}")
    def set_enabled(identifier: str, body: EnabledInput):
        if not any(s["id"] == identifier for s in app.state.db.streamers()):
            raise HTTPException(404, "主播已移出监控")
        app.state.monitor.set_enabled(identifier, body.enabled)
        return {"ok": True}

    @app.delete("/api/streamers/{identifier}")
    def remove(identifier: str):
        app.state.monitor.remove(identifier)
        return {"ok": True}

    @app.patch('/api/streamers/{identifier}/gift-scope')
    def gift_scope(identifier: str, body: GiftScopeInput):
        if not any(s['id'] == identifier for s in app.state.db.streamers()):
            raise HTTPException(404,'主播已移出监控')
        app.state.monitor.set_gift_scope(identifier,body.gift_scope)
        return {'ok':True}

    @app.patch('/api/streamers/{identifier}/chat-enabled')
    def chat_enabled(identifier: str, body: EnabledInput):
        monitor=app.state.monitor
        try:
            with monitor.settings_lock:
                monitor.chat_board.configure(identifier,body.enabled)
                monitor.cache_at=0
        except ValueError as error:
            raise HTTPException(404,str(error)) from None
        return {"enabled":body.enabled}

    @app.post('/api/streamers/{identifier}/chat-board')
    def chat_board(identifier: str, body: ChatQuery):
        try:
            return app.state.monitor.chat_board.read(identifier,body.room_id,body.query,body.page,body.speakers_for,speaker_id=body.speaker_id,
                                                 start_day=body.start_day,end_day=body.end_day,view=body.view)
        except sqlite3.OperationalError as error:
            raise board_read_error(error) from None
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.post('/api/streamers/{identifier}/chat-board/export')
    def chat_export(identifier: str, body: ChatQuery):
        from .chat_export import export_chat
        try:
            return export_chat(app.state.monitor.chat_board, identifier, body)
        except sqlite3.OperationalError as error:
            raise board_read_error(error) from None
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.patch('/api/streamers/{identifier}/entry-enabled')
    def entry_enabled(identifier: str, body: EnabledInput):
        monitor=app.state.monitor
        try:
            with monitor.settings_lock:
                monitor.entry_board.configure(identifier,body.enabled)
                monitor.profile_board.sync_enabled(monitor.entry_board.enabled)
                monitor.cache_at=0
        except ValueError as error:
            raise HTTPException(404,str(error)) from None
        return {"enabled":body.enabled}

    @app.post('/api/streamers/{identifier}/entry-board')
    def entry_board(identifier: str, body: EntryFilters):
        try:
            return app.state.monitor.entry_board.read(identifier, **body.model_dump())
        except sqlite3.OperationalError as error:
            raise board_read_error(error) from None
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.post('/api/streamers/{identifier}/entry-board/export')
    def entry_export(identifier: str, body: EntryFilters):
        from .entry_export import export_entry
        try:
            return export_entry(app.state.monitor.entry_board, identifier, body)
        except sqlite3.OperationalError as error:
            raise board_read_error(error) from None
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.post('/api/streamers/{identifier}/profile-board')
    def profile_board(identifier: str, body: ProfileQuery):
        try:
            return app.state.monitor.profile_board.read(
                identifier, body.room_id, body.query, body.page,
                start_day=body.start_day, end_day=body.end_day, view=body.view, kind=body.kind,
            )
        except sqlite3.OperationalError as error:
            raise board_read_error(error) from None
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.post('/api/streamers/{identifier}/profile-board/export')
    def profile_export(identifier: str, body: ProfileQuery):
        from .profile_export import export_profile
        try:
            return export_profile(app.state.monitor.profile_board, identifier, body)
        except sqlite3.OperationalError as error:
            raise board_read_error(error) from None
        except ValueError as error:
            raise HTTPException(400,str(error)) from None

    @app.patch('/api/streamers/{identifier}/gift-enabled')
    def gift_enabled(identifier:str,body:EnabledInput):
        try:app.state.monitor.set_gift_enabled(identifier,body.enabled)
        except ValueError as error:raise HTTPException(404,str(error)) from None
        return {'ok':True}

    @app.get("/api/streamers/{identifier}/detail")
    def detail(identifier: str, hours: int = 1, room_id: str | None = None,points:bool=True,senders:bool=True):
        if hours not in {1, 6, 24, 168}:
            raise HTTPException(400, "不支持的时间范围")
        return app.state.db.detail(identifier, hours, room_id,points,senders)

    @app.get('/api/streamers/{identifier}/live-calendar')
    def streamer_live_calendar(identifier: str):
        result = app.state.db.live_calendar(identifier)
        if result is None:
            raise HTTPException(404,'主播已移出监控')
        return result

    @app.post('/api/streamers/{identifier}/fan-club')
    def streamer_fan_club(identifier: str):
        target = next((row for row in app.state.db.streamers() if row['id']==identifier),None)
        if not target:raise HTTPException(404,'主播已移出监控')
        monitor = app.state.monitor
        try:
            return monitor.http_data.fan_club_stats(target, monitor.live_status.live_room(identifier))
        except RoomResolutionError as error:
            if error.code=='account_http_unavailable':
                raise HTTPException(403,'请先登录抖音账号，再查询粉丝团') from None
            status = 429 if error.code in {'account_http_busy','account_http_limited','fan_club_access_denied'} else 502
            raise HTTPException(status,str(error)) from None
        except requests.HTTPError as error:
            status = error.response.status_code if error.response is not None else 502
            if status in {401,403,429}:
                raise HTTPException(status,'平台当前限制账号查询粉丝团，请稍后再试') from None
            raise HTTPException(502,'平台粉丝团接口暂时不可用，请稍后重试') from None
        except (ValueError,requests.RequestException,RuntimeError):
            raise HTTPException(502,'暂时无法读取粉丝团统计，请稍后重试') from None

    @app.get('/api/streamers/{identifier}/today-detail')
    def today_detail(identifier:str,senders:bool=False):
        if not any(s['id']==identifier for s in app.state.db.streamers()):
            raise HTTPException(404,'主播已移出监控')
        return app.state.db.today_detail(identifier,include_senders=senders)

    @app.get('/api/streamers/{identifier}/senders')
    def donor_ranking(identifier:str,room_id:str|None=None,search:str=Query(default='',max_length=100),search_mode:GiftSearchMode='exact',day:str|None=None,as_of:float|None=None):
        if as_of is not None and (not math.isfinite(as_of) or as_of<=0 or as_of>time.time()+5):raise HTTPException(400,'时间边界无效')
        try:return app.state.db.gift_records(identifier,room_id=room_id,search=search,search_mode=search_mode,day=day,as_of=as_of,donors_only=True)
        except ValueError:raise HTTPException(400,'日期格式无效') from None

    @app.get("/api/streamers/{identifier}/gifts")
    def gift_records(identifier: str, room_id: str | None = None,
                     search: str = Query(default="", max_length=100), search_mode: GiftSearchMode = "exact", day: str | None = None,
                     page: int = Query(default=1, ge=1, le=100000),
                     page_size: int = Query(default=50, ge=1, le=200),
                     as_of: float | None = None, order: Literal["asc", "desc"] = "desc",senders:bool=True):
        if as_of is not None and (not math.isfinite(as_of) or as_of <= 0 or as_of > time.time() + 5):
            raise HTTPException(400, "历史记录时间边界无效，请刷新")
        try:
            return app.state.db.gift_records(identifier, room_id=room_id, search=search, search_mode=search_mode, day=day,
                                             page=page, page_size=page_size, as_of=as_of, order=order,include_senders=senders)
        except ValueError:
            raise HTTPException(400, "日期格式应为 YYYY-MM-DD") from None

    @app.post("/api/auth/login")
    def login():
        return app.state.monitor.begin_login()

    @app.get('/api/guest')
    def guest_status():
        return app.state.monitor.guests.status()

    @app.post('/api/guest/verify')
    def guest_verify(body:GuestVerificationInput):
        try:return app.state.monitor.begin_guest_verification(body.url)
        except (ValueError,RuntimeError) as error:raise HTTPException(409,str(error)) from None

    @app.post('/api/guest/confirm')
    def guest_confirm():
        try:return app.state.monitor.guests.confirm()
        except RuntimeError as error:raise HTTPException(409,str(error)) from None

    @app.post('/api/guest/cancel')
    async def guest_cancel():
        return await asyncio.to_thread(app.state.monitor.guests.cancel,True)

    @app.post('/api/streamers/{identifier}/check-live')
    def check_live(identifier: str):
        try:return app.state.monitor.check_live_status(identifier)
        except ValueError as error:raise HTTPException(404,str(error)) from None
        except RuntimeError as error:raise HTTPException(409,str(error)) from None

    @app.post('/api/streamers/{identifier}/reconnect-gifts')
    def reconnect_gifts(identifier:str):
        try:return app.state.monitor.reconnect_gifts(identifier)
        except ValueError as error:raise HTTPException(409,str(error)) from None

    @app.post('/api/auth/login/new-profile')
    def login_new_profile():
        return app.state.monitor.begin_login(new_profile=True)

    @app.post('/api/auth/logout')
    def logout():
        try:
            return app.state.monitor.logout()
        except RuntimeError as error:
            raise HTTPException(409,str(error)) from None

    @app.post("/api/auth/check")
    async def auth_check():
        return await asyncio.to_thread(app.state.monitor.auth.verify)

    @app.post("/api/shutdown")
    def shutdown():
        if app.state.shutdown_callback:
            threading_timer(app.state.shutdown_callback)
        return {"ok": True}

    register_pk_routes(app)

    @app.websocket("/ws")
    async def updates(socket: WebSocket):
        origin = socket.headers.get("origin", "")
        if socket.url.hostname not in {"127.0.0.1", "localhost"} or urlsplit(origin).netloc != socket.headers.get("host"):
            await socket.close(code=1008)
            return
        await socket.accept()
        await app.state.publisher.serve(socket)

    web = web_directory(ASSETS)
    if web is not None and web.is_dir():
        app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")

    @app.get("/")
    def index():
        if web is None or not (web / "index.html").is_file():
            return JSONResponse({"detail": "网页未构建或版本不匹配，请在frontend运行npm run build"}, status_code=503)
        return FileResponse(web / "index.html", headers={"Cache-Control": "no-store"})

    return app


def threading_timer(callback):
    import threading
    threading.Timer(0.5, callback).start()

