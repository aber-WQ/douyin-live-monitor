"""Gift accounting fields only; preserve the native wire and existing ledger rules.

The upstream complete User/Gift models contain hundreds of unrelated UI fields.
Numbers, identity, pricing, metadata and combo evidence consumed by the ledger
are declared here with the same field numbers/types. No sender is inferred from
LightGiftMessage.to_user_id (field 5 is the recipient).
"""
from dataclasses import dataclass
import betterproto as b
from .vendor.douyin_proto import Image


@dataclass(eq=False,repr=False)
class GiftGrade(b.Message):
    level:int=b.int64_field(6)
    now_diamond:int=b.int64_field(9)


@dataclass(eq=False,repr=False)
class GiftClubData(b.Message):
    level:int=b.int32_field(2)
    user_fans_club_status:int=b.int32_field(3)
    anchor_id:int=b.int64_field(6)


@dataclass(eq=False,repr=False)
class GiftClub(b.Message):
    data:GiftClubData=b.message_field(1)


@dataclass(eq=False,repr=False)
class GiftUser(b.Message):
    id:int=b.uint64_field(1)
    nick_name:str=b.string_field(3)
    pay_grade:GiftGrade=b.message_field(23)
    fans_club:GiftClub=b.message_field(24)
    display_id:str=b.string_field(38)
    sec_uid:str=b.string_field(46)
    id_str:str=b.string_field(1028)


@dataclass(eq=False,repr=False)
class GiftCommon(b.Message):
    method:str=b.string_field(1)
    msg_id:int=b.uint64_field(2)
    room_id:int=b.uint64_field(3)
    create_time:int=b.uint64_field(4)


@dataclass(eq=False,repr=False)
class AccountingGift(b.Message):
    image:Image=b.message_field(1)
    id:int=b.uint64_field(5)
    combo:bool=b.bool_field(10)
    type:int=b.uint32_field(11)
    diamond_count:int=b.uint32_field(12)
    name:str=b.string_field(16)
    icon:Image=b.message_field(21)


@dataclass(eq=False,repr=False)
class AccountingGiftMessage(b.Message):
    common:GiftCommon=b.message_field(1)
    gift_id:int=b.uint64_field(2)
    group_count:int=b.uint64_field(4)
    repeat_count:int=b.uint64_field(5)
    combo_count:int=b.uint64_field(6)
    user:GiftUser=b.message_field(7)
    to_user:GiftUser=b.message_field(8)
    repeat_end:int=b.uint32_field(9)
    group_id:int=b.uint64_field(11)
    gift:AccountingGift=b.message_field(15)
    total_count:int=b.uint64_field(29)
    # Some schemas encode packed integers. Opaque bytes keep optional recipient data out of the accounting decoder.
    to_user_ids:list[bytes]=b.bytes_field(32)
    send_time:int=b.uint64_field(33)


@dataclass(eq=False,repr=False)
class LightCommon(b.Message):
    method:str=b.string_field(1)
    msg_id:int=b.uint64_field(2)
    room_id:int=b.uint64_field(3)
    create_time:int=b.uint64_field(4)
    user:GiftUser=b.message_field(15)


@dataclass(eq=False,repr=False)
class LightGiftInfo(b.Message):
    gift_id:int=b.int64_field(1)
    diamond_count:int=b.int64_field(3)


@dataclass(eq=False,repr=False)
class LightGiftMessage(b.Message):
    common:LightCommon=b.message_field(1)
    group_count:int=b.int64_field(2)
    repeat_count:int=b.int64_field(3)
    combo_count:int=b.int64_field(4)
    to_user_id:int=b.int64_field(5)
    gift_info:LightGiftInfo=b.message_field(7)
    count:int=b.int64_field(10)
    gift_struct:AccountingGift=b.message_field(13)


def _user_known(user):
    value=str(user.id or user.id_str or '')
    return value not in {'','0'}


def standard_metadata(message,room):
    recipient=str(message.to_user.id or message.to_user.id_str or '')
    return {'gift_id':str(message.gift_id or message.gift.id or ''),
            'room_matches':bool(message.common.room_id and str(message.common.room_id)==str(room['room_id'])),
            'user_known':_user_known(message.user),
            'recipient':'unknown' if recipient in {'','0'} else 'anchor' if recipient==str(room['anchor_id']) else 'other',
            'counter_present':any(getattr(message,k)>0 for k in ['repeat_count','combo_count','group_count','total_count'])}


def light_metadata(payload,room):
    message=LightGiftMessage().parse(payload)
    left=message.gift_info.gift_id;right=message.gift_struct.id
    return {'gift_id':str(left or right or ''),
            'room_matches':bool(message.common.room_id and str(message.common.room_id)==str(room['room_id'])),
            # Presence is evidence only. Common.user's sender role and independent
            # event/quantity semantics still require actual cross-message proof.
            'associated_user_known':_user_known(message.common.user),
            'recipient':'unknown' if message.to_user_id<=0 else 'anchor' if str(message.to_user_id)==str(room['anchor_id']) else 'other',
            'gift_id_conflict':bool(left and right and left!=right),
            'counter_present':any(getattr(message,k)>0 for k in ['repeat_count','combo_count','group_count','count'])}

def gift_profile_events(gift):
    """Only explicit decimal recipient IDs or the event's own recipient."""
    from .chat_board import speaker_identity
    yield ("gift_sender", "", gift.user)
    recipient = gift.to_user
    uid, _ = speaker_identity(recipient)
    ids = set()
    for value in gift.to_user_ids:
        if isinstance(value, bytes):
            if not value.isdigit():
                continue
            value = value.decode("ascii")
        if isinstance(value,str) and value.isascii() and value.isdecimal() and len(value)<=20 and not value.startswith("0"):
            ids.add(value)
    if uid:
        ids.add(uid)
    for target in sorted(ids):
        yield ("gift_receiver", target, recipient if target == uid else GiftUser(id_str=target))
