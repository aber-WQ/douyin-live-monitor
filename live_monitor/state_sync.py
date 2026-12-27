"""Shared workbench patches and per-connection subscriptions on the local WS."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json

from fastapi import WebSocketDisconnect


def state_patch(previous, current, sequence):
    if previous is None:
        return {**current, 'type': 'state_full', 'seq': sequence}
    patch = {
        'type': 'state_patch', 'seq': sequence, 'streamers': [], 'removed': [],
        'meta': {},
    }
    if previous is current:
        return patch
    patch['meta'] = {
        k: v for k, v in current.items()
        if k != 'streamers' and (k not in previous or previous[k] != v)
    }
    if previous['streamers'] is current['streamers']:
        return patch
    old = {row['id']: row for row in previous['streamers']}
    order = []
    reordered = False
    for index, row in enumerate(current['streamers']):
        identifier = row['id']
        order.append(identifier)
        before = old.pop(identifier, None)
        if index >= len(previous['streamers']) or previous['streamers'][index]['id'] != identifier:
            reordered = True
        if before is None:
            patch['streamers'].append(dict(row))
        elif before != row:
            change = {k: v for k, v in row.items() if k not in before or before[k] != v}
            unset = [k for k in before if k not in row]
            if unset:
                change['__unset'] = unset
            patch['streamers'].append({'id': identifier, **change})
    patch['removed'] = list(old)
    if reordered or old:
        patch['order'] = order
    return patch


@dataclass(frozen=True)
class Subscriptions:
    detail: tuple[str, bool] | None = None
    pk: str | None = None
    compact_detail: bool = False

    def apply(self, message):
        if not isinstance(message, str) or len(message) > 512:
            return self
        try:
            command = json.loads(message)
        except ValueError:
            return self
        if not isinstance(command, dict):
            return self
        identifier = command.get('streamer_id')
        if identifier is not None and not (
            isinstance(identifier, str) and 0 < len(identifier) <= 64 and identifier.isalnum()
        ):
            return self
        if command.get('type') == 'pk_subscription':
            return Subscriptions(self.detail, identifier, self.compact_detail)
        if command.get('type') == 'detail_subscription':
            detail = (identifier, command.get('include_senders') is True) if identifier else None
            return Subscriptions(detail, self.pk, bool(detail and command.get('compact') is True))
        return self


class StatePublisher:
    """One per application. Only the event loop owns the bounded patch cache."""

    def __init__(self, monitor, database):
        self.monitor = monitor
        self.database = database
        self._transition = None

    def read(self, selected):
        view = self.monitor.view()
        details = {'detail': None, 'pk_detail': None}
        if selected.detail or selected.pk:
            rows = {row['id']: row for row in view['streamers']}
            if selected.detail and selected.detail[0] in rows:
                identifier, senders = selected.detail
                detail = self.database.today_detail(identifier, include_senders=senders)
                if selected.compact_detail:
                    # The workbench already contains the gift categories. Keep this
                    # projection private; the shared read cache is also used by HTTP.
                    detail = {k: v for k, v in detail.items() if k not in ('gifts', 'today_gifts', 'points')}
                    detail['gift_totals'] = {
                        k: v for k, v in detail['gift_totals'].items() if k != 'top_senders'
                    }
                details['detail'] = detail
            if selected.pk in rows:
                # Bind the PK query to this frame's identity and room. A second
                # Monitor.view() could silently switch rooms during a slow read.
                row = rows[selected.pk]
                details['pk_detail'] = self.monitor.pk.snapshot(row, row.get('room_id'), detail=True)
        return view, details

    def frame(self, previous, current, sequence):
        view, details = current
        if previous is None:
            return {**view, **details, 'type': 'state_full', 'seq': sequence}
        before, old_details = previous
        cached = self._transition
        if cached and cached[0] is before and cached[1] is view:
            patch = cached[2]
        else:
            patch = state_patch(before, view, sequence)
            # A detail-only wake must not evict the shared transition. Never
            # put a connection's sender list, PK details or baseline in it.
            if before is not view:
                self._transition = before, view, patch
        meta = {**patch['meta'], **{k: v for k, v in details.items() if old_details[k] != v}}
        return {**patch, 'seq': sequence, 'meta': meta}

    async def serve(self, socket):
        incremental = socket.query_params.get('protocol') == '2'
        selected = Subscriptions()
        wake = asyncio.Event()
        loop = asyncio.get_running_loop()

        def pk_wake():
            # A callback copied by the collector may outlive its connection.
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(wake.set)

        async def receive():
            nonlocal selected
            try:
                while True:
                    incoming = await socket.receive()
                    if incoming['type'] == 'websocket.disconnect':
                        return
                    updated = selected.apply(incoming.get('text'))
                    if updated != selected:
                        selected = updated
                        wake.set()
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass
            finally:
                wake.set()

        previous = None
        sequence = 0
        self.monitor.pk_listeners.add(pk_wake)
        receiver = asyncio.create_task(receive())
        try:
            while not receiver.done():
                wake.clear()
                requested = selected
                current = await asyncio.to_thread(self.read, requested)
                if receiver.done():
                    break
                # Object identity also detects A -> B -> A while a read is pending.
                if requested is not selected:
                    continue
                sequence += 1
                if incremental:
                    await socket.send_json(self.frame(previous, current, sequence))
                    previous = current
                else:
                    await socket.send_json({**current[0], **current[1]})
                try:
                    await asyncio.wait_for(wake.wait(), timeout=1)
                except TimeoutError:
                    pass
        except (WebSocketDisconnect, RuntimeError, OSError):
            return
        finally:
            self.monitor.pk_listeners.discard(pk_wake)
            receiver.cancel()
            with suppress(asyncio.CancelledError):
                await receiver
            if not self.monitor.pk_listeners:
                self._transition = None
