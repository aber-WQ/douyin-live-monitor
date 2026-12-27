"""Narrow native PK fields, separate from gifts, sports scores and viewers.

Field-number reference: Remember-the-past/douyin_proto,
live-schema-im.171aecd4.proto (webcast.im LinkMicBattle/Finish/Method).
Read only score/identity/time fields and the platform's settlement ranking.
Never expose RTC credentials or raw bodies.
Runtime evidence must contain a matched room and an explicit native battle ID.
"""
from dataclasses import dataclass
import hashlib
import math
import re

import betterproto
from .vendor.douyin_proto import Common,Image


@dataclass(eq=False,repr=False)
class BattleConfig(betterproto.Message):
    play_mode:int=betterproto.int32_field(9)
    team_mode:int=betterproto.int32_field(10)
    activity_mode:int=betterproto.int32_field(11)

@dataclass(eq=False,repr=False)
class BattleSettings(betterproto.Message):
    # webcast.im.BattleSettings; webcast.data has a distinct, incompatible layout.
    battle_id:int=betterproto.int64_field(2)
    start_time_ms:int=betterproto.int64_field(3)
    duration:int=betterproto.int64_field(4)
    channel_id:int=betterproto.int64_field(6)
    match_type:int=betterproto.int64_field(7)
    finished:int=betterproto.int64_field(36)
    mode:int=betterproto.int32_field(10)
    config:BattleConfig=betterproto.message_field(31)

@dataclass(eq=False,repr=False)
class BaseUser(betterproto.Message):
    user_id:int=betterproto.int64_field(1)
    nickname:str=betterproto.string_field(2)
    avatar:Image=betterproto.message_field(3)
    user_id_str:str=betterproto.string_field(5)

@dataclass(eq=False,repr=False)
class BattleUser(betterproto.Message):
    user:BaseUser=betterproto.message_field(1)
    pk_result:int=betterproto.int32_field(8)
    team_id:int=betterproto.int64_field(10)

@dataclass(eq=False,repr=False)
class BattleScore(betterproto.Message):
    score:int=betterproto.int64_field(1)
    user_id:int=betterproto.int64_field(2)
    user_id_str:str=betterproto.string_field(8)
    relative:bool=betterproto.bool_field(11)
    relative_text:str=betterproto.string_field(12)
    large:bool=betterproto.bool_field(13)
    blur:str=betterproto.string_field(15)
    rank:int=betterproto.int64_field(16)
    new_score_open:bool=betterproto.bool_field(17)
    team_text:str=betterproto.string_field(18)
    team_score:int=betterproto.int64_field(19)
    team_rank:int=betterproto.int64_field(20)
    team_relative:bool=betterproto.bool_field(21)
    score_version:int=betterproto.int64_field(24)

@dataclass(eq=False,repr=False)
class LiveScore(betterproto.Message):
    score:int=betterproto.int64_field(1)
    user_id:int=betterproto.int64_field(2)
    relative_text:str=betterproto.string_field(4)
    large:bool=betterproto.bool_field(5)
    blur:str=betterproto.string_field(7)
    rank:int=betterproto.int64_field(8)
    new_score_open:bool=betterproto.bool_field(9)
    team_text:str=betterproto.string_field(10)
    team_score:int=betterproto.int64_field(11)
    team_rank:int=betterproto.int64_field(12)
    team_relative:bool=betterproto.bool_field(13)
    score_version:int=betterproto.int64_field(17)

@dataclass(eq=False,repr=False)
class BattleStart(betterproto.Message):
    common:Common=betterproto.message_field(1)
    settings:BattleSettings=betterproto.message_field(2)
    users:dict[int,BattleUser]=betterproto.map_field(6,betterproto.TYPE_INT64,betterproto.TYPE_MESSAGE)
    relative:bool=betterproto.bool_field(9)


@dataclass(eq=False, repr=False)
class BattleRankUser(betterproto.Message):
    user_id: int = betterproto.int64_field(1)
    nickname: str = betterproto.string_field(2)
    score: int = betterproto.int64_field(4)
    user_id_str: str = betterproto.string_field(5)


@dataclass(eq=False, repr=False)
class BattleArmy(betterproto.Message):
    anchor_id: int = betterproto.int64_field(1)
    ranks: list[BattleRankUser] = betterproto.message_field(2)
    anchor_id_str: str = betterproto.string_field(3)


@dataclass(eq=False,repr=False)
class BattleFinish(betterproto.Message):
    common:Common=betterproto.message_field(1)
    settings:BattleSettings=betterproto.message_field(2)
    # Decode optional army records separately so malformed ranks cannot drop a finish.
    army_payloads: list[bytes] = betterproto.bytes_field(3)
    scores:list[BattleScore]=betterproto.message_field(4)
    end_reason:int=betterproto.int32_field(8)
    users:dict[int,BattleUser]=betterproto.map_field(12,betterproto.TYPE_INT64,betterproto.TYPE_MESSAGE)

@dataclass(eq=False,repr=False)
class BattleLive(betterproto.Message):
    common:Common=betterproto.message_field(1)
    message_type:int=betterproto.int64_field(2)
    channel_id:int=betterproto.int64_field(8)
    duration:int=betterproto.int64_field(16)
    scores:list[LiveScore]=betterproto.message_field(17)
    start_time_ms:int=betterproto.int64_field(26)
    battle_id:int=betterproto.int64_field(104)


# Cross-room PK uses the web client's Teamfight ROOM_BATTLE type. Other
# Teamfight types can describe games entirely within one live room.
@dataclass(eq=False, repr=False)
class RoomBattlePlayer(betterproto.Message):
    user_id: int = betterproto.int64_field(1)
    score: int = betterproto.int64_field(2)
    score_str: str = betterproto.string_field(3)
    score_fuzzy: str = betterproto.string_field(4)
    user_id_str: str = betterproto.string_field(9)


@dataclass(eq=False, repr=False)
class RoomBattleTeam(betterproto.Message):
    team_id: int = betterproto.int64_field(1)
    score: int = betterproto.int64_field(2)
    score_str: str = betterproto.string_field(3)
    score_fuzzy: str = betterproto.string_field(4)
    players: list[RoomBattlePlayer] = betterproto.message_field(6)
    is_score_fuzzy: bool = betterproto.bool_field(7)
    owner_id: int = betterproto.int64_field(8)
    team_id_str: str = betterproto.string_field(9)


@dataclass(eq=False, repr=False)
class RoomBattleInfo(betterproto.Message):
    battle_id: int = betterproto.int64_field(1)
    battle_id_str: str = betterproto.string_field(2)
    battle_type: int = betterproto.int32_field(3)
    status: int = betterproto.int32_field(4)
    start_time: int = betterproto.int64_field(5)
    duration: int = betterproto.int64_field(6)
    teams: list[RoomBattleTeam] = betterproto.message_field(9)
    winner_id: int = betterproto.int64_field(10)
    current_time_ms: int = betterproto.int64_field(11)
    winner_id_str: str = betterproto.string_field(18)


@dataclass(eq=False, repr=False)
class RoomBattleControl(betterproto.Message):
    common: Common = betterproto.message_field(1)
    message_type: int = betterproto.int32_field(2)
    info: RoomBattleInfo = betterproto.message_field(3)


@dataclass(eq=False, repr=False)
class RoomBattleScores(betterproto.Message):
    common: Common = betterproto.message_field(1)
    info: RoomBattleInfo = betterproto.message_field(2)


ROOM_BATTLE = 2
TEAMFIGHT_PLAYING = 2
TEAMFIGHT_POST_BATTLE = {3, 4, 5}  # Punishment, finished or showing the result.
TEAMFIGHT_START = 2
TEAMFIGHT_UPDATE = 3
TEAMFIGHT_FINISH = 5
TEAMFIGHT_POST_MESSAGES = {4, 6}
FULL_SCORE = re.compile(r'[0-9]{1,19}')


KINDS={'webcastlinkmicbattlemethod':('start',BattleStart),
       'webcastlinkmicbattlefinishmethod':('finish',BattleFinish),
       'webcastlinkmicmethod':('score',BattleLive),'linkmicmethod':('score',BattleLive),
       'webcastlinkmicteamfightmessage':('room_battle', RoomBattleControl),
       'webcastlinkmicteamfightscoremessage':('room_battle', RoomBattleScores)}
MILLION_DISPLAY_LABELS=frozenset({'100万+','领先100万+','落后100万+'})
NUMERIC_GAP_LABEL = re.compile(r'(领先|落后)([1-9][0-9]{0,18})')

def identity(number,text=''):
    left=str(number) if number>0 else ''
    right=text if isinstance(text,str) and re.fullmatch(r'[1-9][0-9]{0,23}',text) else ''
    if left and right and left!=right:return None
    return left or right or None


def _room_battle_points(entry, fuzzy=False):
    present = entry.is_set('score')
    display = entry.score_fuzzy or ('' if fuzzy else entry.score_str)
    if not present and not display and not fuzzy:
        return None
    value = None
    decimal = FULL_SCORE.fullmatch(display)
    if not fuzzy and not entry.score_fuzzy:
        if present and entry.score >= 0 and (not display or decimal and int(display) == entry.score):
            value = str(entry.score)
        elif not present and decimal and int(display) < 2**63:
            value = str(int(display))
    return {'value': value, 'display': display[:64] or None, 'exact': value is not None}


def _decode_room_battle(event, message, now):
    info = message.info
    typed = info.is_set('battle_type')
    if typed and info.battle_type != ROOM_BATTLE:
        return None
    is_control = isinstance(message, RoomBattleControl)
    if is_control and not typed:
        return None
    status = info.status if info.is_set('status') else None
    message_type = message.message_type if is_control else None
    if message_type == TEAMFIGHT_FINISH or (message_type in TEAMFIGHT_POST_MESSAGES and status in TEAMFIGHT_POST_BATTLE):
        kind = 'finish'
    elif message_type == TEAMFIGHT_START and status in (None, TEAMFIGHT_PLAYING):
        kind = 'start'
    elif status == TEAMFIGHT_PLAYING and message_type in (None, TEAMFIGHT_UPDATE):
        kind = 'score'
    elif status is None and not is_control:
        kind = 'score'
    else:
        return None

    battle = identity(info.battle_id, info.battle_id_str)
    at = message.common.create_time or info.current_time_ms
    at = at / 1000 if at >= 10**12 else at
    start = info.start_time or None
    if start is not None and start >= 10**12:
        start /= 1000
    if (not battle or not 946684800 <= at <= now + 60 or len(info.teams) > 2
            or start is not None and not 946684800 <= start <= at + 5):
        return None
    end = start + info.duration if start is not None and 0 < info.duration <= 86400 else None
    players, scores, teams = {}, [], {}
    for team in info.teams:
        team_id = identity(team.team_id, team.team_id_str)
        if not team_id or team_id in teams or len(team.players) > 32:
            return None
        teams[team_id] = _room_battle_points(team, team.is_score_fuzzy)
        for member in team.players:
            uid = identity(member.user_id, member.user_id_str)
            if not uid or uid in players:
                return None
            players[uid] = {'anchor_id': uid, 'team_id': team_id}
            reading = _room_battle_points(member)
            if reading is not None:
                scores.append({'anchor_id': uid, **reading, 'present_fields': list(reading)})
        owner = identity(team.owner_id)
        if owner:
            match = players.setdefault(owner, {'anchor_id': owner, 'team_id': team_id})
            if match['team_id'] != team_id:
                return None
    if not teams and kind != 'finish':
        return None
    return {'kind': kind, 'battle_id': battle, 'at': at, 'started_at': start, 'scheduled_end': end,
            'event_id': str(event.msg_id or message.common.msg_id or hashlib.sha256(event.payload).hexdigest()),
            'players': list(players.values()), 'scores': scores, 'team_mode': 1, 'room_battle_teams': teams,
            'requires_known_room_battle': not teams or not typed or (status is None and not is_control),
            'room_battle_winner': identity(info.winner_id, info.winner_id_str) if kind == 'finish' else None,
            'finished_explicit': kind == 'finish', 'source_method': event.method}


def _contribution_ranks(payloads):
    if len(payloads) > 64:
        return {}
    rankings = {}
    conflicts = set()
    for payload in payloads:
        try:
            army = BattleArmy().parse(payload)
        except (ValueError, TypeError, IndexError, EOFError):
            continue
        anchor = identity(army.anchor_id, army.anchor_id_str)
        if anchor is None or anchor in conflicts or not army.ranks:
            continue
        members = army.ranks[:30]
        entries = []
        seen = set()
        # List position is the platform's rank. Retain only the display fields.
        for rank, viewer in enumerate(members, 1):
            uid = identity(viewer.user_id, viewer.user_id_str)
            has_score = viewer.is_set('score')
            if uid is None or uid in seen or (has_score and viewer.score < 0):
                break
            seen.add(uid)
            entries.append({'rank': rank, 'nickname': viewer.nickname[:120],
                            'score': str(viewer.score) if has_score else None})
        if len(entries) != len(members):
            continue
        if anchor in rankings and rankings[anchor] != entries:
            conflicts.add(anchor)
            del rankings[anchor]
        else:
            rankings[anchor] = entries
    return rankings


def native_score(score,global_relative=False):
    wire_present={f for f in score.__dataclass_fields__ if score.is_set(f)}
    # Missing scalar is unknown, even though proto3 supplies a default zero.
    # One side may carry a single space where the other has the gap text.
    # A spacer is neither a score nor a reason to ignore the other label.
    primary, relative_text = score.blur.strip(), score.relative_text.strip()
    display_label=primary or relative_text
    spacer=not display_label and bool(score.blur or score.relative_text)
    blur=display_label[:64]
    version=score.score_version if 'score_version' in wire_present else None
    versioned_open=score.new_score_open and version is not None and version>0
    labels={primary,relative_text}-{''}
    # A plain cap may coexist with a directional cap. Opposite directional
    # labels or an unrelated display format do not confirm an open update.
    compatible_cap_labels=labels<=MILLION_DISPLAY_LABELS and len(labels-{'100万+'})<=1
    numeric_gap = NUMERIC_GAP_LABEL.fullmatch(display_label) if len(labels) == 1 else None
    # In the 2026-12-01 live nine-player round, the display capped at 100万+
    # while new_score_open + score_version continued carrying non-capped score
    # integers on BOTH LinkMic methods. Team integers independently matched all
    # members in every observed version. Read the wire integer, not the text.
    # An unopened/missing/sentinel-only counter remains unknown.
    decimal=bool(re.fullmatch(r'[0-9]+',blur));present='score' in wire_present
    versioned_cap=versioned_open and bool(display_label) and compatible_cap_labels
    capped_open=bool(score.new_score_open and version is not None and present and compatible_cap_labels
        and (display_label=='100万+' or versioned_cap) and score.score>1_000_000)
    opened=bool(score.new_score_open and (capped_open or not blur or decimal and (not present or int(blur)==score.score)))
    hidden=(bool(blur and not decimal) or bool(global_relative or getattr(score,'relative',False) or score.large)) and not opened
    value=str(score.score) if present and score.score>=0 and not hidden else str(int(blur)) if opened and decimal and not present else None
    if spacer:
        # Keep an explicit, opened wire integer only. A padding-only frame
        # cannot authorize a hidden counter, a missing scalar or the 1M cap.
        value = (str(score.score) if versioned_open and present and score.score > 0
                 and score.score != 1_000_000 and (not score.large or score.score > 1_000_000)
                 else None)
    # Open display metadata can accompany a score revision in a separate message.
    # Any other label or explicitly supplied scalar must be evaluated on its own.
    incomplete_open_score=bool(versioned_open and not present and (compatible_cap_labels or numeric_gap))
    team_hidden=score.team_relative or bool(score.team_text and not re.fullmatch(r'[0-9]+',score.team_text))
    # The retained raw team packets also carried directional, exact gap text
    # alongside an independent absolute team_score, with the same open flags.
    if (score.new_score_open and 'score_version' in wire_present and 'team_score' in wire_present
            and re.fullmatch(r'(?:领先|落后)[0-9]+|(?:领先|落后)?100万\+',score.team_text or '')):
        team_hidden=False
    team=str(score.team_score) if 'team_score' in wire_present and score.team_score>=0 and not team_hidden else None
    present_fields=[]
    for fields,keys in [(['score','blur','relative_text','relative','large','new_score_open'],['value','display','exact']),
                        (['rank'],['rank']),(['team_score','team_text','team_relative'],['team_value','team_display']),
                        (['team_rank'],['team_rank']),(['score_version'],['version'])]:
        if any(f in wire_present for f in fields):present_fields.extend(keys)
    reading = {'value':value,'display':blur or ('100万+' if score.large and value is None else None),
            'exact':value is not None,'rank':score.rank if 'rank' in wire_present and score.rank>0 else None,
            'team_value':team,'team_display':score.team_text[:64] or None,
            'team_rank':score.team_rank if 'team_rank' in wire_present and score.team_rank>0 else None,
            'version':version,'incomplete_open_score':incomplete_open_score,'present_fields':present_fields}
    if numeric_gap and versioned_open and present and score.score >= 0:
        direction, amount = numeric_gap.groups()
        signed_gap = int(amount) if direction == '领先' else -int(amount)
        reading['numeric_gap_evidence'] = (score.score, signed_gap)
    return reading


def _confirm_numeric_gap_scores(scores, candidates, players):
    if len(scores) != 2 or scores[0]['anchor_id'] == scores[1]['anchor_id']:
        return
    if players and {p['anchor_id'] for p in players} != {s['anchor_id'] for s in scores}:
        return
    # A native gap checks the wire integer against an independently readable
    # peer in the same packet and revision. An absent wire score stays unknown.
    for index, raw_score, signed_gap in candidates:
        reading, peer = scores[index], scores[1 - index]
        if (peer['value'] is not None and reading['version'] == peer['version']
                and raw_score - int(peer['value']) == signed_gap):
            reading.update(value=str(raw_score), exact=True)

def decode_pk(event,room,now):
    spec=KINDS.get(event.method.lower())
    if spec is None:return None
    if len(event.payload)>512*1024:raise ValueError('PK消息超出限定大小')
    kind,cls=spec;msg=cls().parse(event.payload)
    if not msg.common.is_set('room_id') or str(msg.common.room_id)!=str(room['room_id']):return None
    if kind == 'room_battle':
        return _decode_room_battle(event, msg, now)
    if not msg.common.is_set('create_time'):return None
    at=msg.common.create_time
    if 1000000000000<=at<1000000000000000:at/=1000
    if not math.isfinite(at) or at<=0 or at>now+60:return None
    settings=msg.settings if kind!='score' else None
    battle=msg.battle_id if kind=='score' else settings.battle_id
    if battle<=0:return None
    players=[]
    if kind!='score':
        if len(msg.users)>64:return None
        for key,info in msg.users.items():
            uid=identity(info.user.user_id,info.user.user_id_str)
            if uid is None or uid!=str(key):return None
            urls=info.user.avatar.url_list_list
            avatar=next((u for u in urls if isinstance(u,str) and u.startswith('https://')), '')
            players.append({'anchor_id':uid,'nickname':info.user.nickname[:120],'avatar':avatar,
                            'team_id':str(info.team_id) if info.team_id>0 else None,
                            'pk_result':info.pk_result if kind=='finish' and info.is_set('pk_result') else None})
    scores=[]
    gap_candidates = []
    for score in getattr(msg,'scores',[]):
        uid=identity(score.user_id,getattr(score,'user_id_str',''))
        if uid is None:return None
        reading = native_score(score,getattr(msg,'relative',False))
        evidence = reading.pop('numeric_gap_evidence', None)
        if evidence is not None:
            gap_candidates.append((len(scores), *evidence))
        scores.append({'anchor_id':uid,**reading})
    if len(scores)>64:return None
    if gap_candidates:
        _confirm_numeric_gap_scores(scores, gap_candidates, players)
    own=str(room['anchor_id'])
    if kind=='start' and own not in {p['anchor_id'] for p in players}:return None
    if kind=='score' and own not in {s['anchor_id'] for s in scores}:return None
    raw_start=settings.start_time_ms if settings else msg.start_time_ms
    duration=settings.duration if settings else msg.duration
    start=raw_start/1000 if raw_start>0 else None
    if start is not None and (start>now+60 or start<946684800):return None
    end=start+duration if start is not None and 0<duration<=86400 else None
    normalized = {'kind':kind,'battle_id':str(battle),'at':at,'event_id':str(event.msg_id or msg.common.msg_id or hashlib.sha256(event.payload).hexdigest()),
            'started_at':start,'scheduled_end':end,'players':players,'scores':scores,
            'mode':settings.mode if settings and settings.is_set('mode') else None,
            'play_mode':settings.config.play_mode if settings and settings.config.is_set('play_mode') else None,
            'team_mode':settings.config.team_mode if settings and settings.config.is_set('team_mode') else None,
            'end_reason':msg.end_reason if kind=='finish' else None,
            # The native terminal method is itself explicit; real final packets
            # omit the optional settings.finished scalar.
            'finished_explicit':kind=='finish','source_method':event.method}
    if kind == 'finish' and (rankings := _contribution_ranks(msg.army_payloads)):
        normalized['contribution_ranks'] = rankings
    if kind == 'finish':
        # A retransmission may add the other side's final fields under the
        # same envelope id. Deduplicate exact copies, not distinct batches.
        normalized['event_id'] += ':' + hashlib.sha256(event.payload).hexdigest()
        gaps = [(scores[index]['anchor_id'], scores[index]['version'], raw, gap)
                for index, raw, gap in gap_candidates if scores[index]['value'] is None]
        if gaps:
            normalized['finish_gap_candidates'] = gaps
    return normalized
