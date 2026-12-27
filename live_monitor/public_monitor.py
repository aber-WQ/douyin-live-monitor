"""Public room state and shared guest WS scheduling, independent of account auth."""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import threading
import time

import betterproto
from websockets.asyncio.client import connect
from .audience import OnlineTraffic, minute_at
from .diagnostics import RoomDiagnostics
from .live_status import status_from_packet
from .message_api import FeedClock,MessageSocket,consume_messages,restriction_delay
from .profile_board import rich_pieces
from .sources import GuestDouyinClient
from .session_metrics import observe_online, observe_likes, exact_count, native_like_total
from .vendor.douyin_proto import ControlMessage,LikeMessage,RoomUserSeqMessage


@dataclass
class EventLabel(betterproto.Message):
    key: str = betterproto.string_field(1)


@dataclass
class EventHeader(betterproto.Message):
    msg_id: int = betterproto.uint64_field(2)
    room_id: int = betterproto.uint64_field(3)
    create_time: int = betterproto.uint64_field(4)
    display: EventLabel = betterproto.message_field(8)


@dataclass
class ImageBrief(betterproto.Message):
    url_list_list: list[str] = betterproto.string_field(1)


@dataclass
class FollowBrief(betterproto.Message):
    following_count: int = betterproto.uint64_field(1)
    follower_count: int = betterproto.uint64_field(2)


@dataclass
class UserBadgeBrief(betterproto.Message):
    title: str = betterproto.string_field(2)


@dataclass
class GradeBrief(betterproto.Message):
    total_diamond_count: int = betterproto.int64_field(1)
    name: str = betterproto.string_field(3)
    level: int = betterproto.int64_field(6)
    next_diamond: int = betterproto.int64_field(8)
    now_diamond: int = betterproto.int64_field(9)
    this_grade_min_diamond: int = betterproto.int64_field(10)
    this_grade_max_diamond: int = betterproto.int64_field(11)
    upgrade_need_consume: int = betterproto.int64_field(21)
    score: int = betterproto.int64_field(25)


@dataclass
class ClubDataBrief(betterproto.Message):
    club_name: str = betterproto.string_field(1)
    level: int = betterproto.int32_field(2)
    user_fans_club_status: int = betterproto.int32_field(3)
    badge: UserBadgeBrief = betterproto.message_field(4)
    available_gift_ids: list[int] = betterproto.int64_field(5)
    anchor_id: int = betterproto.int64_field(6)


@dataclass
class ClubBrief(betterproto.Message):
    data: ClubDataBrief = betterproto.message_field(1)
    prefer_data: dict[int, ClubDataBrief] = betterproto.map_field(
        2, betterproto.TYPE_INT32, betterproto.TYPE_MESSAGE
    )


@dataclass
class ChatSpeaker(betterproto.Message):
    """Only the user attributes consumed by the opt-in boards.

    Field numbers mirror vendor/douyin.proto message User; the complete
    douyin_proto.User is used by tests and is attribute-compatible here.
    The .24 additions are additive: existing consumers read a subset.
    """
    id: int = betterproto.uint64_field(1)
    short_id: int = betterproto.uint64_field(2)
    nick_name: str = betterproto.string_field(3)
    gender: int = betterproto.uint32_field(4)
    signature: str = betterproto.string_field(5)
    level: int = betterproto.uint32_field(6)
    avatar_thumb: ImageBrief = betterproto.message_field(9)
    verified: bool = betterproto.bool_field(12)
    experience: int = betterproto.uint32_field(13)
    city: str = betterproto.string_field(14)
    follow_info: FollowBrief = betterproto.message_field(22)
    pay_grade: GradeBrief = betterproto.message_field(23)
    fans_club: ClubBrief = betterproto.message_field(24)
    special_id: str = betterproto.string_field(26)
    display_id: str = betterproto.string_field(38)
    sec_uid: str = betterproto.string_field(46)
    fan_ticket_count: int = betterproto.uint64_field(1022)
    id_str: str = betterproto.string_field(1028)
    age_range: int = betterproto.uint32_field(1045)


@dataclass
class PieceUserBrief(betterproto.Message):
    user: ChatSpeaker = betterproto.message_field(1)


@dataclass
class PieceImageBrief(betterproto.Message):
    image: ImageBrief = betterproto.message_field(1)


@dataclass
class TextPieceBrief(betterproto.Message):
    string_value: str = betterproto.string_field(3)
    user_value: PieceUserBrief = betterproto.message_field(4)
    image_value: PieceImageBrief = betterproto.message_field(8)


@dataclass
class TextBrief(betterproto.Message):
    key: str = betterproto.string_field(1)
    default_patter: str = betterproto.string_field(2)
    pieces_list: list[TextPieceBrief] = betterproto.message_field(4)


@dataclass
class ObservedChat(betterproto.Message):
    common: EventHeader = betterproto.message_field(1)
    user: ChatSpeaker = betterproto.message_field(2)
    content: str = betterproto.string_field(3)
    sender_only: bool = betterproto.bool_field(4)
    gift_image: ImageBrief = betterproto.message_field(10)
    agree_msg_id: int = betterproto.uint64_field(11)
    priority_level: int = betterproto.uint32_field(12)
    event_time: int = betterproto.uint64_field(15)
    send_review: bool = betterproto.bool_field(16)
    from_intercom: bool = betterproto.bool_field(17)
    chat_by: str = betterproto.string_field(20)
    individual_chat_priority: int = betterproto.uint32_field(21)
    rtf_content: TextBrief = betterproto.message_field(22)


@dataclass
class ObservedEntry(betterproto.Message):
    common: EventHeader = betterproto.message_field(1)
    user: ChatSpeaker = betterproto.message_field(2)
    member_count: int = betterproto.int64_field(3)
    is_set_to_admin: bool = betterproto.bool_field(5)
    is_top_user: bool = betterproto.bool_field(6)
    rank_score: int = betterproto.int64_field(7)
    top_user_no: int = betterproto.int64_field(8)
    enter_type: int = betterproto.int64_field(9)
    action: int = betterproto.uint64_field(10)
    action_description: str = betterproto.string_field(11)
    user_id: int = betterproto.int64_field(12)
    pop_str: str = betterproto.string_field(14)
    user_enter_tip_type: int = betterproto.int64_field(20)
    anchor_enter_tip_type: int = betterproto.int64_field(21)
    user_open_id: str = betterproto.string_field(5000)


@dataclass
class ObservedSocial(betterproto.Message):
    common: EventHeader = betterproto.message_field(1)
    user: ChatSpeaker = betterproto.message_field(2)
    share_type: int = betterproto.uint64_field(3)
    action: int = betterproto.int64_field(4)
    share_target: str = betterproto.string_field(5)
    follow_count: int = betterproto.uint64_field(6)


@dataclass
class ObservedClub(betterproto.Message):
    common: EventHeader = betterproto.message_field(1)
    action: int = betterproto.int32_field(2)
    content: str = betterproto.string_field(3)
    user: ChatSpeaker = betterproto.message_field(4)


EVENT_TYPES = {'WebcastChatMessage':ObservedChat,'WebcastMemberMessage':ObservedEntry,
               'WebcastSocialMessage':ObservedSocial,'WebcastFansclubMessage':ObservedClub}
OBSERVED_INTERACTIONS = {*EVENT_TYPES, 'WebcastLikeMessage'}
ROOM_SIGNALS = {'WebcastRoomUserSeqMessage','WebcastControlMessage'}
SOCIAL_EVENTS = {(1,'room_follow_msg'):'follow_events',(3,'room_share_msg'):'share_events'}
CLUB_EVENTS = {(2,'fansclub_participate_v2'):'club_joins',(1,'fansclub_level_up_v2'):'club_upgrades'}


def observed_kind(message):
    if isinstance(message,ObservedChat):
        return None if message.send_review or message.from_intercom else 'chat_count'
    if isinstance(message,ObservedEntry):
        return 'entry_count' if message.action==1 else None
    if isinstance(message,ObservedSocial):
        return SOCIAL_EVENTS.get((message.action,message.common.display.key))
    return CLUB_EVENTS.get((message.action,message.common.display.key))


def profile_events(message, field):
    """Native fields the .24 extended board keeps; no inference, no new requests."""
    pairs = []
    if field == 'chat_count':
        if getattr(message, 'sender_only', False):
            return []
        pairs.append(('chat', ''))
        meta = []
        for label, value in (
            ('平台事件时间', getattr(message, 'event_time', 0)),
            ('优先级', getattr(message, 'priority_level', 0)),
            ('单独聊天优先级', getattr(message, 'individual_chat_priority', 0)),
            ('同意消息号', getattr(message, 'agree_msg_id', 0)),
        ):
            if value:
                meta.append(f'{label}={value}')
        if getattr(message, 'chat_by', ''):
            meta.append(f"来源={message.chat_by[:64]}")
        if meta:
            pairs.append(('chat_meta', ' · '.join(meta)))
        pairs.extend(rich_pieces(getattr(message, 'rtf_content', None)))
        image = getattr(message, 'gift_image', None)
        urls = getattr(image, 'url_list_list', None) or [] if image is not None else []
        if urls:
            pairs.append(('image', urls[0]))
    elif field == 'entry_count':
        parts = []
        for label, value in (
            ('进场类型', getattr(message, 'enter_type', 0)),
            ('房间成员数', getattr(message, 'member_count', 0)),
            ('排名分', getattr(message, 'rank_score', 0)),
            ('顶级用户编号', getattr(message, 'top_user_no', 0)),
            ('进场提示类型', getattr(message, 'user_enter_tip_type', 0)),
            ('主播进场提示类型', getattr(message, 'anchor_enter_tip_type', 0)),
            ('用户编号', getattr(message, 'user_id', 0)),
        ):
            if value:
                parts.append(f'{label}={value}')
        for label, flag in (
            ('是否管理员', getattr(message, 'is_set_to_admin', False)),
            ('是否顶级用户', getattr(message, 'is_top_user', False)),
        ):
            if flag:
                parts.append(label)
        for label, text in (
            ('动作描述', getattr(message, 'action_description', '')),
            ('弹窗文案', getattr(message, 'pop_str', '')),
        ):
            if text:
                parts.append(f'{label}={str(text)[:64]}')
        pairs.append(('entry', ' · '.join(parts)))
    elif field in ('follow_events', 'share_events'):
        kind = 'follow' if field == 'follow_events' else 'share'
        detail = getattr(message, 'share_target', '') or ''
        extra = getattr(message, 'share_type', 0) or getattr(message, 'follow_count', 0)
        if extra:
            detail = (detail + f' · 数值={extra}').strip(' ·')
        pairs.append((kind, detail))
    elif field in ('club_joins', 'club_upgrades'):
        kind = 'club_join' if field == 'club_joins' else 'club_upgrade'
        pairs.append((kind, str(getattr(message, 'content', '') or '')[:MAX_DETAIL_TEXT]))
    return pairs


MAX_DETAIL_TEXT = 512


def timestamp(seconds_or_ms):
    return seconds_or_ms / 1000 if seconds_or_ms >= 10**12 else seconds_or_ms


class PublicRoom:
    def __init__(self,manager,streamer):
        self.manager=manager;self.streamer=dict(streamer);self.lock=threading.RLock()
        self.stop_event=threading.Event()
        previous=manager.db.latest(streamer['id']) or {}
        self.state={**previous,**streamer,'room_id':previous.get('room_id'),'status':'checking',
            'status_text':'正在读取公开数据','normal_source':'guest_http','online':None,'online_at':None,
            'online_delta':None,'popularity_at':None,'popularity_delta':None,'supporters_delta':None,
            'title':'','last_error':None,'last_error_code':None,'failure_stage':None}
        self.diagnostics=RoomDiagnostics();self.retry_at=0.;self.failures=0;self.packet_room=None;self.packet_at=None
        self.session_open_room = None
        self.follower_end_room = None
        self.traffic = OnlineTraffic()
        self.traffic_proof = None
        self.traffic_minute = None
        self.traffic_popularity = None
        self.traffic_connection_at = None
        self.room_feed = None
        self.last_like_at = None
        self.last_feed_at = None
        self.offline_seen = False
        self.metrics_loaded_room = previous.get('room_id') if 'session_likes' in previous else None

    def update(self,**values):
        with self.lock:self.state.update(values)
        self.manager.cache_at=0

    def adopt_room(self,room):
        if str(room['anchor_id'])!=str(self.streamer['anchor_id']):return
        if any(self.streamer.get(k)!=room.get(k) for k in ['nickname','avatar']):
            self.manager.db.update_streamer(self.streamer['id'],room)
        with self.lock:
            changed=self.state.get('room_id')!=room['room_id']
            initialize = (changed or self.metrics_loaded_room != room['room_id']
                          or room.get('status') == 2 and self.session_open_room != room['room_id'])
            if self.stop_event.is_set():
                return
            if changed:
                self.flush_session()
                if self.session_open_room:
                    self.end_traffic('next_room' if room.get('status') == 2 else 'confirmed_offline')
            if initialize:
                if room.get('status') == 2:
                    self.manager.db.open_session(self.streamer['id'], room['room_id'])
                    self.session_open_room = room['room_id']
                self.update(**self.manager.db.session_metrics(self.streamer['id'], room['room_id']))
                self.metrics_loaded_room = room['room_id']
            self.streamer.update({k:room[k] for k in ['nickname','avatar','url'] if k in room})
            if changed:
                self.update(online=None,online_at=None,online_delta=None,hour_start=None,popularity=None,supporters=None,
                            supporters_approx=None,supporters_approx_at=None,supporters_display='',
                            popularity_approx=None,popularity_approx_at=None,popularity_display='')
            self.update(room_id=room['room_id'],title=room.get('title',''),nickname=room['nickname'],avatar=room.get('avatar',''))
            if room.get('status') == 2:
                self.offline_seen = False
                self.note_traffic_live(time.time())

    def opened(self):
        self.diagnostics.opened();self.failures=0
        self.update(normal_source='guest_ws',status='live',status_text='直播中',last_error=None,last_error_code=None,failure_stage=None)

    def process(self,event,room,since,connection=None):
        with self.lock:
            if self.stop_event.is_set() or self.state.get('room_id')!=room['room_id']:return
        if hasattr(self.manager,'pk'):
            self.manager.pk.consume(self.streamer,event,room,since,getattr(connection,'feed_clock',None))
        if event.method in ROOM_SIGNALS:
            self.room_signal(event,room,'guest_ws',connection)
        elif event.method in OBSERVED_INTERACTIONS:
            self.interaction(event,room,'guest_ws',connection)
        elif event.method=='WebcastLightGiftMessage':
            self.diagnostics.observe_light(event.payload,room)
        # Guest messages never enter gift storage, valuation, or +N watermarks.

    def room_signal(self,event,room,source,connection):
        """Use the current scene and physical connection before touching public data."""
        room_id = room['room_id']
        online = event.method == 'WebcastRoomUserSeqMessage'
        message = (RoomUserSeqMessage() if online else ControlMessage()).parse(event.payload)
        native_room = message.common.room_id
        if native_room and str(native_room) != str(room_id):
            return False
        if online and (not message.is_set('total') or not exact_count(message.total)):
            return False
        if not online and message.status != 3:
            return False
        watcher = self.manager.live_status
        scene = None if online else watcher.control_token(self.streamer['id'],room_id)
        with self.lock:
            if connection is None:return False
            observed=self._feed_time(room,source,connection,message.common.create_time,time.time())
            if observed is None:return False
            if self.last_feed_at is not None and observed < self.last_feed_at:
                return False
            if online:
                if self.online(message.total,source,room_id,observed):
                    self.last_feed_at = observed
                    board=getattr(self.manager,'profile_board',None)
                    if board and board.enabled.get(self.streamer["id"]) == str(self.streamer["anchor_id"]):
                        pairs=[]
                        for kind,items in (('contributor',message.ranks_list),
                                           ('seat',message.seats_list)):
                            for item in items or []:
                                detail="/".join(f"{label}={getattr(item,field)}" for label,field in
                                                (("名次","rank"),("分数","score")) if item.is_set(field))
                                if getattr(item,'score_description',''):
                                    detail+=f"/文案={str(item.score_description)[:64]}"
                                pairs.append((kind,detail,item.user))
                        title=self.state.get('title') or ''
                        if title:
                            pairs.append(('room_title',str(title)[:512],None))
                        if pairs:
                            board.observe(self.streamer,room_id,
                                          message.common.msg_id or event.msg_id,
                                          time.time(),events=pairs)
                    return True
                return False
            if scene is None:return False
            snapshot = watcher.commit_room_end(self.streamer['id'],room_id,token=scene)
        # The callback acquires the monitor's wider locks, after the feed commits.
        if snapshot is None:return False
        watcher.changed(self.streamer['id'],snapshot,None)
        return True

    def _feed_time(self, room, source, connection, native, now):
        if (self.stop_event.is_set() or self.session_open_room!=room['room_id']
                or str(room['anchor_id'])!=str(self.streamer['anchor_id'])):
            return None
        if connection is not None or self.room_feed is not None:
            if connection is None or self.room_feed!=(room['room_id'],source,connection):return None
        if not native:return now
        offset = self._clock_offset(connection)
        observed=timestamp(native)
        start=(self.traffic_connection_at or 0) + offset
        opened=int(start) if native < 10**12 else int(start*1000)/1000
        if observed < opened:
            return None
        local = observed - offset
        return min(local,now) if -2<=now-local<=30 else None

    @staticmethod
    def _clock_offset(connection):
        clock = getattr(connection, 'feed_clock', None)
        return clock.offset if isinstance(clock, FeedClock) else 0.0

    def interaction(self,event,room,source,connection=None):
        now = time.time()
        with self.lock:
            if self.stop_event.is_set() or self.session_open_room!=room['room_id']:
                return
            if event.method=='WebcastLikeMessage':
                message = LikeMessage().parse(event.payload)
                native=message.common.create_time
                at=self._feed_time(room,source,connection,native,now)
                if at is None or native_like_total(message,room) is None:return
                # Some rooms send exact cumulative totals with no event timestamp.
                # Use one local receipt per frame, on the verified live feed only.
                receipt = not native and connection is not None and bool(message.common.room_id)
                if receipt:
                    clock = getattr(connection, 'feed_clock', None)
                    if isinstance(clock, FeedClock) and clock.received_at is not None:
                        at = clock.received_at
                    if not (self.traffic_connection_at or 0) <= at <= now or now - at > 30:
                        return
                    msg_id = message.common.msg_id or event.msg_id
                    if msg_id and not self.traffic.first_message('like_total', msg_id):
                        return
                    receipt = bool(msg_id)
                if at < (self.state.get('session_likes_at') or 0) or at < (getattr(self,'last_like_at',None) or 0):return
                self.last_like_at=at
                accepted=observe_likes(self.state,event.payload,room,at,message=message)
                if accepted and (native or receipt):
                    self.traffic.observe_likes(message.total,at,(source, 'receipt' if receipt else 'native'))
                else:
                    self.traffic.interrupt_likes(at)
                if accepted:
                    board=getattr(self.manager,'profile_board',None)
                    if board:
                        board.observe(self.streamer,room['room_id'],
                                      message.common.msg_id or event.msg_id,now,
                                      user=message.user,kind='like')
                self.manager.cache_at=0
                return
            if (connection is not None or self.room_feed is not None) and self.room_feed!=(room['room_id'],source,connection):
                return
            message = EVENT_TYPES[event.method]().parse(event.payload)
            if message.common.room_id and str(message.common.room_id)!=str(room['room_id']):
                return
            field=observed_kind(message)
            if field is None:
                return
            # Some room-scoped event methods omit Common.create_time entirely.
            # Their native ID still identifies a received event, not a platform-time total.
            at=timestamp(message.common.create_time)
            if not at and str(message.common.room_id)!=str(room['room_id']):
                return
            local = at - self._clock_offset(connection) if at else now
            event_id = message.common.msg_id or event.msg_id
            accepted = self.traffic.event(field,event_id,local,now,self.traffic_connection_at,source)
            anchor_matches=str(room.get('anchor_id'))==str(self.streamer['anchor_id'])
            if (accepted and field=='chat_count' and not message.sender_only and anchor_matches):
                board=getattr(self.manager,'chat_board',None)
                if board:
                    board.observe(self.streamer,room['room_id'],message.content,event_id,now,message.user)
            if accepted and field=='entry_count' and anchor_matches:
                board=getattr(self.manager,'entry_board',None)
                if board:
                    board.observe(self.streamer,room['room_id'],event_id,now,message.user)
            if accepted and anchor_matches:
                board=getattr(self.manager,'profile_board',None)
                if board and board.enabled.get(self.streamer['id']) == str(self.streamer['anchor_id']):
                    pairs=profile_events(message,field)
                    if pairs:
                        board.observe(self.streamer,room['room_id'],event_id,now,
                                      user=message.user,events=pairs,
                                      open_id=getattr(message,'user_open_id',''))

    def online(self,value,source,room_id=None,native_at=None):
        if not exact_count(value):return False
        with self.lock:
            if self.stop_event.is_set() or room_id is not None and self.state.get('room_id')!=room_id:return False
            old=self.state.get('online')
            observed = time.time() if native_at is None else native_at
            last = self.state.get('online_at') or 0
            if observed < last or (observed == last and source.endswith('_http')):return False
            previous_source=self.state.get('online_source')
            delta=value-old if old is not None and source==previous_source else None
            self.state.update(online=value,online_delta=delta,online_at=observed,online_source=source,normal_source=source)
            observe_online(self.state,value,observed)
            if source in ('guest_ws', 'gift_ws') and self.session_open_room == room_id and room_id:
                self.traffic.observe(value, observed, source)
        self.manager.cache_at=0
        return True

    def observe_packet(self, room_id, at, source):
        with self.lock:
            if self.session_open_room==room_id and not self.stop_event.is_set():
                self.traffic.observe_packet(at, source)

    def observe_fast_rank(self, row, now):
        with self.lock:
            if self.session_open_room==row.get('room_id') and self.session_open_room and not self.stop_event.is_set():
                self.traffic.observe_fast_rank(row,now)

    def note_traffic_live(self, at):
        with self.lock:
            if not self.stop_event.is_set() and self.session_open_room:
                if self.traffic_minute is None:
                    self.manager.db.note_audience_live(self.streamer['anchor_id'], self.session_open_room, at)
                    self.traffic_minute = minute_at(at)
                self.traffic_proof = max(at, self.traffic_proof or 0)

    def break_traffic(self, room_id, opening=False, *, source=None, connection=None):
        with self.lock:
            if self.session_open_room == room_id:
                if not opening and connection is not None and self.room_feed != (room_id,source,connection):
                    return
                self.traffic.disconnect()
                self.traffic_connection_at = time.time() if opening else None
                self.room_feed = (room_id,source,connection) if opening and connection is not None else None
                self.last_like_at = None
                self.last_feed_at = None
                self.state['online_delta'] = None

    def traffic_batch(self, minute, force=False):
        if not self.session_open_room or (not force and self.traffic_minute == minute):
            return None
        # Keep enough recent minutes open for late platform events and coverage.
        ready = {key: value for key, value in self.traffic.minutes.items() if force or key < minute - 60}
        return self.streamer['anchor_id'], self.session_open_room, ready, self.traffic_popularity, self.traffic_proof

    def traffic_saved(self, batch, minute):
        for key in batch[2]:
            del self.traffic.minutes[key]
        self.traffic_minute = minute
        self.traffic_popularity = None
        self.traffic_proof = None

    def flush_traffic(self, now):
        with self.lock:
            minute = minute_at(now)
            batch = self.traffic_batch(minute, force=True)
            if batch:
                self.manager.db.save_audience([batch])
                self.traffic_saved(batch, minute)

    def end_traffic(self, source, at=None):
        with self.lock:
            if self.offline_seen and not self.session_open_room:
                return
            now = time.time() if at is None else at
            if self.session_open_room:
                self.follower_end_room = (self.session_open_room, now)
            self.flush_traffic(now)
            self.manager.db.end_audience(self.streamer['anchor_id'], self.session_open_room, now, source)
            self.traffic = OnlineTraffic()
            self.traffic_connection_at = None
            self.room_feed = None
            self.last_like_at = None
            self.last_feed_at = None
            self.traffic_minute = None
            self.traffic_proof = None
            self.session_open_room = None
            self.offline_seen = True

    def flush_session(self):
        with self.lock:row=dict(self.state)
        self.manager.db.save_session_metrics([row])
        self.flush_traffic(time.time())

    def record_diagnostic(self,phase,outcome,**fields):
        self.manager.record_diagnostic(streamer_id=self.streamer['id'],phase=phase,outcome=outcome,source='guest_ws',**fields)

    def record_message_failure(self,error,phase,method='frame'):
        self.record_diagnostic(phase,'failed',error_type=type(error).__name__,reason_code='public_message_failed')

    def log_diagnostics(self,error=None):pass

    def view(self):
        now=time.time()
        with self.lock:
            row=dict(self.state)
            packet_at=self.packet_at if self.packet_room==row.get('room_id') else None
            if self.session_open_room and self.session_open_room==row.get('room_id'):
                row.update(self.traffic.rates(now,row.get('normal_source')))
        row.update(self.manager.live_status.snapshot(self.streamer['id']))
        if row.get('enabled',True) and row['status']=='live':status_from_packet(row,packet_at)
        status=row['stream_status'];row['normal_status']=status
        row.update(status='live' if status=='live' else 'offline' if status=='offline' else 'checking',
            status_text='直播中' if status=='live' else '未开播' if status=='offline' else '公开状态待确认')
        if status!='live':row.update(online=None,online_delta=None,online_stale=True)
        if not row.get('online_at') or now-row['online_at']>60:row.update(online_stale=True,online_delta=None)
        row['session_likes_stale'] = bool(row.get('session_likes_at') and (status!='live' or now-row['session_likes_at']>60))
        if row.get('hour_start')!=int(now//3600)*3600:
            row.update(popularity=None,supporters=None,popularity_delta=None,supporters_delta=None,
                       supporters_approx=None,supporters_approx_at=None,supporters_display='',
                       popularity_approx=None,popularity_approx_at=None,popularity_display='')
        return row


class GuestConsumer:
    """Connection-local cancellation over a persistent public logical row."""
    def __init__(self,row,room_id):
        self.row=row;self.state=row.state;self.diagnostics=row.diagnostics
        self.feed_clock=FeedClock()
        self.room_id=room_id
        self.stop_event=threading.Event();self.reconnect=threading.Event();self.ws=None
    def __getattr__(self,key):return getattr(self.row,key)
    def opened(self):
        self.row.packet_at=None;self.row.packet_room=None
        self.row.break_traffic(self.room_id,opening=True,source='guest_ws',connection=self)
        self.row.opened()
    def process(self,event,room,since):
        if not self.stop_event.is_set():
            self.row.process(event,room,since,self)
    def consume(self,payload,room,since,acknowledge=None):
        with self.row.lock:
            valid=not self.row.stop_event.is_set() and self.row.state.get('room_id')==room['room_id']
        if not valid:
            self.stop_event.set()
            if self.ws:self.ws.close()
            return None
        response=consume_messages(self,payload,room,since,acknowledge,clock=self.feed_clock)
        if response:
            with self.row.lock:
                if self.row.state.get('status')=='live':
                    self.row.packet_room=room['room_id'];self.row.packet_at=time.time()
                    if response.messages_list:self.row.observe_packet(room['room_id'],self.row.packet_at,'guest_ws')
        return response


class AsyncPeer:
    def __init__(self,ws,loop):
        self.ws,self.loop=ws,loop;self.pending=deque();self.closed=False
    def send(self,payload,opcode=None):self.pending.append(payload)
    def close(self):
        self.closed=True
        self.loop.call_soon_threadsafe(lambda:asyncio.create_task(self.ws.close()))
    async def flush(self):
        while self.pending:await self.ws.send(self.pending.popleft())


class PublicMonitor:
    def __init__(self,manager):
        self.manager=manager;self.lock=threading.RLock();self.rows={}
        self.flush_lock=threading.Lock()
        self.pending_batches=[]
        self.suspended={};self.tasks={};self.consumers={};self.stopped=False
        self.pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='guest-prepare')
        from .follower_metrics import FollowerSampling
        self.followers=FollowerSampling(manager)
        self.loop=asyncio.new_event_loop();self.thread=threading.Thread(target=self.run,daemon=True,name='guest-messages')
        self.started=threading.Event()

    def start(self):self.thread.start();self.started.wait(5)

    def sync(self,streamers):
        with self.lock:
            wanted={s['id']:s for s in streamers if s['enabled']}
            for key in list(self.rows):
                if key not in wanted:
                    removed=self.rows.pop(key);removed.stop_event.set();removed.flush_session()
            for key,streamer in wanted.items():
                row=self.rows.get(key)
                if not row or row.streamer.get('anchor_id')!=streamer.get('anchor_id'):
                    if row:row.stop_event.set()
                    self.rows[key]=PublicRoom(self.manager,streamer)
                else:
                    row.streamer=dict(streamer)
                    with row.lock:row.state.update(streamer)

    def row(self,identifier):
        with self.lock:return self.rows.get(identifier)

    def evidence(self,identifier):
        row=self.row(identifier)
        if not row:return None
        packet=row.packet_at
        if not packet or not 0<=time.time()-packet<=30:return None
        with row.lock:state=dict(row.state)
        if row.packet_room!=state.get('room_id'):return None
        if state.get('status')!='live':return None
        return {**row.streamer,'room_id':state['room_id'],'status':2,'title':state.get('title',''),'_packet_at':packet}

    def changed(self,identifier,snapshot,room):
        row=self.row(identifier)
        if not row:return
        if room:row.adopt_room(room)
        if snapshot['stream_status']=='offline':
            if row.session_open_room:
                row.flush_session();self.manager.db.end_session(row.session_open_room)
            row.end_traffic(snapshot.get('status_check', {}).get('source') or 'confirmed_offline', snapshot.get('stream_status_at'))
            with row.lock:row.packet_room=None;row.packet_at=None
            row.update(status='offline',online=None,online_at=None)
        elif room and snapshot['stream_status']=='live':
            row.update(status='live')
            if type(room.get('online')) is int:
                provider=snapshot.get('status_check',{}).get('confirmed_http_source')
                row.online(room['online'],'account_http' if provider=='account' else 'guest_http',room['room_id'],
                           snapshot.get('stream_status_at'))

    async def _suspend(self,identifier,anchor_id=None):
        row=self.row(identifier)
        anchor_id=anchor_id or (row.streamer['anchor_id'] if row else None)
        self.suspended[identifier]=anchor_id
        closing=[]
        for key,consumer in list(self.consumers.items()):
            if key!=identifier and (not anchor_id or consumer.row.streamer['anchor_id']!=anchor_id):continue
            consumer.stop_event.set()
            with consumer.row.lock:consumer.row.packet_at=None;consumer.row.packet_room=None
            if consumer.ws:consumer.ws.close()
            if key in self.tasks:closing.append(self.tasks[key])
        if closing:await asyncio.shield(asyncio.gather(*closing))

    def suspend(self,identifier,stop,anchor_id=None):
        if not self.started.is_set():return
        future=asyncio.run_coroutine_threadsafe(self._suspend(identifier,anchor_id),self.loop)
        while not stop.is_set():
            try:future.result(timeout=.25);return
            except TimeoutError:continue
        # Never start the login socket until guest cleanup actually finishes.
        raise RuntimeError('礼物连接准备已取消')

    def resume(self,identifier):
        if self.started.is_set() and not self.stopped:self.loop.call_soon_threadsafe(self.suspended.pop,identifier,None)

    def guest_recovered(self):
        if self.started.is_set() and not self.stopped:
            self.loop.call_soon_threadsafe(self._resume_after_verification)

    def _resume_after_verification(self):
        with self.lock:
            for row in self.rows.values():
                if getattr(row,'verification_deferred',False):
                    row.retry_at=0.
                    row.verification_deferred=False

    def prepare(self,row,consumer,room):
        client=getattr(self.manager,'guest_client',GuestDouyinClient)();client.cancelled=consumer.stop_event.is_set
        try:
            binder=getattr(self.manager.live_status,'bind_public_client',None)
            if binder:binder(client,row.streamer)
            client.prepare_live_room(room)
            return client
        except BaseException:client.close();raise

    async def stream(self,row,room):
        key=row.streamer['id'];consumer=GuestConsumer(row,room['room_id']);self.consumers[key]=consumer
        client=None;socket=None;delay=5
        try:
            async with self.preparing:
                if consumer.stop_event.is_set():return
                client=await self.loop.run_in_executor(self.pool,self.prepare,row,consumer,room)
                if consumer.stop_event.is_set() or self.row(key) is not row:return
                socket=MessageSocket(consumer,client,room,time.time())
                url=await self.loop.run_in_executor(self.pool,socket.api.websocket_url)
            if consumer.stop_event.is_set() or key in self.suspended or room['anchor_id'] in self.suspended.values():return
            async with connect(url,additional_headers={'cookie':socket.api.websocket_cookie(url),'user-agent':client.user_agent},
                    user_agent_header=None,origin='https://live.douyin.com',ping_interval=None,open_timeout=12,close_timeout=3,max_queue=8,max_size=16*1024**2) as ws:
                peer=AsyncPeer(ws,self.loop);consumer.ws=peer
                consumer.opened();socket.counters['connections']+=1
                next_heartbeat=time.monotonic()
                while not consumer.stop_event.is_set() and not peer.closed and self.row(key) is row:
                    now=time.monotonic()
                    if now>=next_heartbeat:
                        if now-socket.last_packet>max(60,2*socket.heartbeat_seconds):break
                        socket._send_heartbeat(peer);next_heartbeat=now+socket.heartbeat_seconds
                        await peer.flush()
                    try:payload=await asyncio.wait_for(ws.recv(),max(.05,next_heartbeat-time.monotonic()))
                    except asyncio.TimeoutError:continue
                    socket._received(peer,payload);await peer.flush()
        except Exception as error:
            if not consumer.stop_event.is_set():
                row.verification_deferred=getattr(error,'wait_reason',None)=='manual_verification'
                if not row.verification_deferred:row.failures+=1
                delay=max(min(120,5*2**min(row.failures,5)),restriction_delay(error),getattr(error,'retry_seconds',0))
                response=getattr(error,'response',None)
                status=getattr(response,'status_code',None)
                code=vars(error).get('code')
                if code=='guest_verification_required':delay=max(120,delay)
                if status==429:
                    code='http_rate_limited'
                row.update(last_error=type(error).__name__,last_error_code=code or (f'http_{status}' if status else None),failure_stage='public_messages')
                row.record_diagnostic('message_connection','failed',error_type=type(error).__name__,reason_code=code,retry_seconds=delay)
        finally:
            if socket:socket.done.set();socket._record_closed()
            row.break_traffic(room['room_id'],source='guest_ws',connection=consumer)
            if client:client.close()
            row.retry_at=0. if consumer.stop_event.is_set() else time.monotonic()+delay
            self.consumers.pop(key,None)

    async def main(self):
        self.preparing=asyncio.Semaphore(2);self.started.set()
        try:
            while not self.stopped:
                with self.lock:rows=dict(self.rows)
                held_anchors=set(self.suspended.values())
                for key,task in list(self.tasks.items()):
                    consumer=self.consumers.get(key);row=rows.get(key)
                    current=self.manager.live_status.live_room(key)
                    peer=consumer.ws if consumer else None
                    connected=bool(peer and not peer.closed)
                    offline=connected and not current and self.manager.live_status.snapshot(key)['stream_status']=='offline'
                    wrong_room=consumer and current and current['room_id']!=consumer.room_id
                    if (not row or key in self.suspended or row.streamer['anchor_id'] in held_anchors
                            or (not current and not connected) or offline or wrong_room):
                        if consumer:
                            consumer.stop_event.set()
                            if consumer.ws:consumer.ws.close()
                    if task.done():
                        self.tasks.pop(key)
                        try:task.result()
                        except Exception:
                            self.manager.record_diagnostic(phase='message_connection',outcome='failed',source='guest_ws',reason_code='public_task_failed')
                for key,row in rows.items():
                    room=self.manager.live_status.live_room(key)
                    if key not in self.tasks and key not in self.suspended and row.streamer['anchor_id'] not in held_anchors and room and time.monotonic()>=row.retry_at:
                        self.tasks[key]=asyncio.create_task(self.stream(row,room))
                await asyncio.sleep(.25)
        finally:
            for consumer in list(self.consumers.values()):
                consumer.stop_event.set()
                if consumer.ws:consumer.ws.close()
            await asyncio.gather(*self.tasks.values(),return_exceptions=True)

    def run(self):
        asyncio.set_event_loop(self.loop)
        try:self.loop.run_until_complete(self.main())
        finally:
            self.pool.shutdown(wait=True)
            self.followers.close()
            self.loop.close()

    def statistics(self):
        with self.lock:count=len(self.rows)
        return {'enabled_rooms':count,'guest_connections':sum(bool(c.ws and not c.ws.closed) for c in list(self.consumers.values())),
            'guest_tasks':len(self.tasks),'shared_message_threads':int(self.thread.is_alive()),'preparation_workers':2}

    def save_traffic(self, samples, now):
        minute = minute_at(now)
        # Swap out completed buckets under one room lock at a time. If SQLite
        # fails, commit this exact detached batch before detaching another one.
        with self.flush_lock:
            self._commit_detached()
            for room, row in samples:
                with room.lock:
                    if room.stop_event.is_set() or room.session_open_room != row.get('room_id'):
                        continue
                    popularity, observed = row.get('popularity'), row.get('popularity_value_at')
                    prior = room.traffic_popularity
                    if (row['stream_status'] == 'live' and exact_count(popularity) and observed
                            and (not prior or observed > prior[0])):
                        room.traffic_popularity = observed, popularity
                    if row['stream_status'] == 'live':
                        room.traffic.refresh_rates()
                        room.traffic.observe_rank(row,now)
                        online,online_at=row.get('online'),row.get('online_at')
                        if exact_count(online) and online_at and not row.get('online_stale') and 0<=now-online_at<=30:
                            bucket=room.traffic.bucket(now)
                            bucket['sample_online_peak']=max(online,bucket.get('sample_online_peak',online))
                    room.traffic.observe_pk(row.get('audience_pk'),now)
                    batch = room.traffic_batch(minute)
                    if batch:
                        if any(batch[2:]):
                            self.pending_batches.append(batch)
                        room.traffic_saved(batch,minute)
            if self.pending_batches:
                self._commit_detached()
            elif getattr(self,'projection_minute',None)!=minute:
                self.manager.db.commit_gift_minutes()
            self.projection_minute=minute

    def _commit_detached(self):
        if self.pending_batches:
            self.manager.db.save_audience(list(self.pending_batches))
            self.pending_batches.clear()

    def flush_detached(self):
        with self.flush_lock:
            self._commit_detached()

    def stop(self):
        from .operations import Shutdown
        close=Shutdown()
        self.stopped=True
        if self.thread.ident:close.join(self.thread,35)
        else:
            close.step('preparation',self.pool.shutdown,wait=True)
            close.step('event loop',self.loop.close)
        close.step('previous traffic',self.flush_detached)
        with self.lock:rows=list(self.rows.values())
        close.step('session metrics',self.manager.db.save_session_metrics,[dict(row.state) for row in rows])
        for row in rows:close.step('last interval',row.flush_traffic,time.time())
        close.finish()
