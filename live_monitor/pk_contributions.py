"""Accept a time-stamped native ranking per participant, never a computed board.

The retained WebcastLinkMicArmiesMethod packets have no battle ID. They cannot
start, resume, settle or score a battle. Require an exact roster and two
numbered messages enclosing the packet on the same physical feed. A partial
feed's preview is kept separate until the native finish verifies its timing.
"""
from collections import Counter, deque
from dataclasses import dataclass

import betterproto

from .vendor.douyin_proto import Common

ARMIES_METHOD = 'WebcastLinkMicArmiesMethod'
MAX_BRACKET_SECONDS = 15


@dataclass(eq=False, repr=False)
class UserArmy(betterproto.Message):
    user_id: int = betterproto.int64_field(1)
    score: int = betterproto.int64_field(2)
    nickname: str = betterproto.string_field(3)


@dataclass(eq=False, repr=False)
class UserArmies(betterproto.Message):
    users: list[UserArmy] = betterproto.message_field(1)


@dataclass(eq=False, repr=False)
class AnchorArmy(betterproto.Message):
    anchor_id: int = betterproto.int64_field(1)
    members: UserArmies = betterproto.message_field(2)


@dataclass(eq=False, repr=False)
class ArmiesMessage(betterproto.Message):
    common: Common = betterproto.message_field(1)
    # Decode map entries separately to detect duplicate keys. Field 3 repeats
    # the lists without the mapping. It is not another set of contributions.
    sides: list[AnchorArmy] = betterproto.message_field(2)
    rank_list_v2: bytes = betterproto.bytes_field(4)


def _entries(users):
    # The platform can reuse one opaque ID for different displayed rows.
    # These are ordered observations, never a count of distinct people.
    identities = Counter(user.user_id for user in users[:30])
    entries = []
    previous = None
    for index, user in enumerate(users[:30], 1):
        score = user.score if user.is_set('score') else None
        if (user.user_id <= 0 or not user.nickname
                or score is None or score < 0 or (previous is not None and score > previous)):
            return None
        previous = score
        entries.append({'rank': index, 'nickname': user.nickname[:120], 'score': str(score)})
        if identities[user.user_id] > 1:
            entries[-1]['identity_unconfirmed'] = True
    return entries


def _participants(record):
    # Keys in user_armies_map are *anchors*, not team IDs. A contribution
    # belongs to one anchor even when a battle is played as two teams.
    players = record['players']
    if (record.get('score_basis', 'individual') != 'individual'
            or not 2 <= len(players) <= 64 or any(p.get('team_conflict') for p in players)):
        return set()
    if len(players) == 2 and (record.get('team_mode') or any(p.get('team_id') for p in players)):
        return set()
    ids = {p['anchor_id'] for p in players}
    return ids if len(ids) == len(players) and record['anchor_id'] in ids else set()


class ObservedContributions:
    """Per-room, per-round. Only the per-socket clock is kept, not the peer."""

    def __init__(self, previous=None):
        self.feed = None
        self.pending = {}
        # Keep both extremes of each second. A fixed number of score frames
        # can otherwise cover less than a second in a busy room. Include the
        # allowed clock skew and both sides of a delayed packet.
        self.bounds = deque(maxlen=60 + 2 * MAX_BRACKET_SECONDS + 2)
        self.status = {}
        self.preview = None
        self.fragment = False
        # A rematch can begin before the preceding finish is delivered.
        # Retain only the prior pair and boundary, never their viewer lists.
        self.prior_pair = _participants(previous) if previous else set()
        self.prior_end = previous.get('finished_at') if previous else None

    def _remember_clock(self, at):
        if self.bounds and int(self.bounds[-1][0]) == int(at):
            self.bounds[-1] = (self.bounds[-1][0], at)
        else:
            self.bounds.append((at, at))

    def stage(self, current, feed, payload, now):
        if (feed is None or feed is not self.feed or current['state'] != 'active'
                or (current['coverage_gap'] and not self.fragment) or len(payload) > 512 * 1024):
            return
        message = ArmiesMessage().parse(payload)
        common = message.common
        if str(common.room_id) != current['room_id']:
            return
        if (common.msg_id <= 0
                or not 10**12 <= common.create_time < 10**15 or message.is_set('rank_list_v2')
                or len(message.sides) != len(self.anchors)
                or {str(s.anchor_id) for s in message.sides} != self.anchors):
            for anchor in self.anchors:
                self.status.setdefault(anchor, 'unverified')
            return
        at = common.create_time / 1000
        # The score packet may arrive first or share this millisecond with
        # Armies. Still require strictly earlier AND later numbered evidence.
        if (not self.not_before < at < self.end
                or not now - MAX_BRACKET_SECONDS <= at <= now + 60
                or not any(0 < at - t <= MAX_BRACKET_SECONDS
                           for pair in reversed(self.bounds) for t in pair)):
            for anchor in self.anchors:
                self.status.setdefault(anchor, 'timing')
            return
        for side in message.sides:
            anchor = str(side.anchor_id)
            entries = _entries(side.members.users)
            if not entries:
                if not self.pending.get(anchor):
                    self.status[anchor] = 'empty'
                continue
            self.status[anchor] = 'pending'
            queue = self.pending.setdefault(anchor, {})
            # Keep independent whole snapshots. A later invalid/empty list or
            # a newer list waiting for its right boundary must not erase one.
            if at not in queue:
                queue[at] = entries
                if len(queue) > 16:
                    del queue[min(queue)]

    def _publish(self, current, right):
        prior = (self.preview or {}) if self.fragment else current.get('observed_contribution_ranks', {})
        updates = {}
        for anchor, queue in self.pending.items():
            last = prior.get(anchor, {}).get('at', 0)
            for at in sorted(t for t in queue if t < right):
                entries = queue.pop(at)
                if at > last and right - at <= MAX_BRACKET_SECONDS:
                    updates[anchor] = {'at': at, 'entries': entries}
            if not queue:
                self.status[anchor] = 'verified' if anchor in updates or anchor in prior else 'timing'
        if updates:
            if self.fragment:
                self.preview = {**prior, **{k: dict(v, partial=True) for k, v in updates.items()}}
            else:
                current['observed_contribution_ranks'] = {**prior, **updates}

    def clear(self):
        self.feed = self.preview = None
        self.pending.clear()
        self.bounds.clear()
        self.status.clear()

    def _finish_fragment(self, current, event):
        # An unnumbered live preview must not become history solely because
        # a finish arrived. Verify the native start, duration and each side's
        # matching podium from this exact finish, independently.
        start, end = event.get('started_at'), event.get('scheduled_end')
        if not (self.preview and start and end and event.get('finished_explicit')):
            return
        if self.start and self.start != start:
            return
        final = event.get('contribution_ranks', {})
        for anchor, board in self.preview.items():
            podium = final.get(anchor, [])
            at = board['at']
            if (not start < at < end or not at < event['at'] <= at + MAX_BRACKET_SECONDS
                    or len(podium) < 3 or len(board['entries']) < 3):
                continue
            if all(a == b and a.get('nickname') and a.get('score') is not None
                   for a, b in zip(podium[:3], board['entries'][:3])):
                saved = current.get('observed_contribution_ranks', {})
                if at > saved.get(anchor, {}).get('at', 0):
                    current['observed_contribution_ranks'] = {**saved, anchor: board}

    def bracket(self, current, feed, event, incoming_ids, cursor):
        """Called only after accepting an explicitly numbered PK event."""
        roster = _participants(current)
        if feed is None or not roster or current['state'] == 'interrupted':
            self.clear()
            return
        if self.feed is not feed or self.anchors != roster:
            self.clear()
        if (event['kind'] == 'start' and self.feed is feed and not self.fragment
                and current['start_observed'] and not current['coverage_gap']
                and self.start == current['started_at'] and self.end == current['scheduled_end']
                and incoming_ids == roster):
            # Repeated open on this same physical feed is not a handoff and
            # cannot stand in for a later numbered score or settlement.
            return
        if event['kind'] == 'start' or self.feed is None:
            self.clear()
            if event['kind'] == 'finish' or incoming_ids != roster:
                return
            self.anchors = roster
            self.start = current['started_at']
            self.end = current['scheduled_end'] or float('inf')
            self.cursor = self.not_before = max(cursor, self.start or 0)
            self._remember_clock(self.cursor)
            self.fragment = not (event['kind'] == 'start' and current['start_observed']
                                 and current['scheduled_end'] and not current['coverage_gap'])
            if self.fragment:
                # Do not reuse a pre-handoff bracket. Wait out the admissible
                # delay for a previous round and require fresh score frames.
                self.not_before += MAX_BRACKET_SECONDS
            elif self.prior_pair == self.anchors:
                # Unnumbered lists inside the previous round's admissible
                # delay window can still belong to that round.
                boundary = min(self.start, self.prior_end or self.start)
                self.not_before = max(self.not_before, boundary + MAX_BRACKET_SECONDS)
            self.feed = feed
            return
        if not self.fragment and (current['coverage_gap'] or current['started_at'] != self.start
                                  or current['scheduled_end'] != self.end):
            self.clear()
            return
        if incoming_ids == self.anchors and event['at'] > self.cursor:
            self._publish(current, event['at'])
            self.cursor = event['at']
            self._remember_clock(self.cursor)
        if event['kind'] == 'finish':
            if self.fragment and incoming_ids == self.anchors:
                self._finish_fragment(current, event)
            self.clear()
