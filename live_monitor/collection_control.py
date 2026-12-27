"""Shared ordered gift dispatch. Public monitoring never waits for these leases."""

import time
import threading
from collections import OrderedDict


def alive(worker):
    thread = getattr(worker, "thread", None)
    return bool(thread and thread.is_alive())


def reliable_offline(snapshot):
    check = snapshot.get("status_check", {})
    return snapshot["stream_status"] == "offline" and (
        not check.get("using_last_confirmation") or check.get("account_evidence_fresh")
    )


class CollectionControl:
    def __init__(self, monitor, worker_factory):
        self.monitor = monitor
        self.worker_factory = worker_factory
        self.aliases = monitor.db.duplicate_aliases()
        self.waiting = OrderedDict()
        self.capture_states = {}
        self.capture_lock = threading.RLock()
        self.migrate_settings()

    def capture(self, identifier, kind, reason=""):
        with self.capture_lock:
            if (
                identifier in self.capture_states
                and self.capture_states[identifier] == kind
            ):
                return
            self.monitor.db.record_capture(identifier, kind, reason)
            self.capture_states[identifier] = kind

    def migrate_settings(self):
        saved = self.monitor.db.setting("collection", {})
        maximum = saved.get("max_rooms", 5)
        if type(maximum) is not int or not 1 <= maximum <= 5:
            maximum = 5
        # Old browser/direct/env switches have no runtime path in this version.
        if saved != {"max_rooms": maximum}:
            self.monitor.db.set_setting("collection", {"max_rooms": maximum})

    def snapshot(self):
        m = self.monitor
        with m.lock:
            workers = list(m.workers.values()) + list(m.retiring)
        return {
            "max_rooms": m.capacity.limit,
            "active_rooms": sum(
                bool(w.state.get("status") == "live" and w.ws) for w in workers
            ),
            "reserved_rooms": m.capacity.count(),
            "waiting_rooms": len(self.waiting),
            "normal_rooms": len(m.public.rows) if hasattr(m, "public") else 0,
            "duplicate_rows": len(self.aliases),
        }

    def missing_status(self, streamer):
        if streamer["id"] in self.aliases:
            return {
                "status": "duplicate",
                "status_text": "同主播重复记录",
                "duplicate_of": self.aliases[streamer["id"]],
            }
        return (
            {"status": "checking", "status_text": "公开状态待确认"}
            if streamer["enabled"]
            else {"status": "paused", "status_text": "已暂停"}
        )

    def gift_status(self, streamer):
        m = self.monitor
        key = streamer["id"]
        if not streamer["enabled"]:
            return "paused", "普通监控已暂停"
        if not streamer.get("gift_enabled"):
            return "disabled", "礼物关闭"
        if key in self.aliases:
            return "duplicate", "重复主播"
        with m.lock:
            worker = m.workers.get(key)
        if worker and alive(worker):
            status = worker.state.get("status", "connecting")
            return (
                ("collecting", "礼物采集中")
                if status == "live"
                else ("reconnecting", "礼物重连中")
                if status == "reconnecting"
                else ("connecting", "礼物连接中")
            )
        if m.auth.status()["state"] in {"missing", "expired", "logging_in"}:
            return "waiting_login", "等待登录"
        if m.live_status.snapshot(key)["stream_status"] == "offline":
            return "waiting_live", "等待开播"
        if worker and getattr(worker, "retry_at", 0) > time.monotonic():
            return "reconnecting", "礼物重连中"
        return "waiting_capacity", "等待礼物名额"

    def _retire(self, workers):
        m = self.monitor
        for worker in workers:
            worker.close()
        with m.lock:
            m.retiring = list(
                {id(w): w for w in [*m.retiring, *workers] if alive(w)}.values()
            )

    def refresh_aliases(self):
        self.aliases = self.monitor.db.duplicate_aliases()
        self.reconcile()

    def start_enabled(self):
        self.reconcile()

    def reconcile(self):
        m = self.monitor
        if m.stop_event.is_set() or not m.settings_lock.acquire(blocking=False):
            return
        try:
            streamers = m.db.streamers()
            by_id = {s["id"]: s for s in streamers}
            intent = {
                s["id"]: s
                for s in streamers
                if s["enabled"]
                and s.get("gift_enabled")
                and s["id"] not in self.aliases
            }
            with m.lock:
                removed = [
                    m.workers.pop(key) for key in list(m.workers) if key not in intent
                ]
                m.retiring = [w for w in m.retiring if alive(w)]
            for worker in removed:
                self.capture(worker.streamer["id"], None)
            self._retire(removed)
            for key in list(self.waiting):
                if key not in intent:
                    self.waiting.pop(key, None)
            auth = m.auth.status()
            for key, streamer in intent.items():
                snapshot = m.live_status.snapshot(key)
                confirmed_offline = reliable_offline(snapshot)
                if confirmed_offline:
                    self.capture(key, None)
                with m.lock:
                    worker = m.workers.get(key)
                if worker:
                    if worker.streamer.get("anchor_id") != streamer.get("anchor_id"):
                        worker.close()
                        if alive(worker):
                            continue
                    worker.streamer = dict(streamer)
                    worker.update(gift_scope=streamer.get("gift_scope", "anchor"))
                    if confirmed_offline:
                        worker.close()
                        worker.update(
                            status="offline",
                            status_text="未开播",
                            last_error=None,
                            last_error_code=None,
                            failure_stage=None,
                        )
                    elif alive(worker) and auth["state"] in {"missing", "expired"}:
                        worker.close()
                    if alive(worker):
                        continue
                if key not in self.waiting:
                    self.waiting[key] = None
            if auth["state"] in {"missing", "expired", "logging_in"}:
                for key in intent:
                    if m.live_status.snapshot(key)["stream_status"] == "live":
                        self.capture(key, "login_required", "礼物等待登录")
                return
            for key in list(self.waiting):
                streamer = intent.get(key)
                if not streamer:
                    continue
                # Unknown/restricted guest status is not an account login verdict.
                # The leased worker must independently prove the account room.
                snapshot = m.live_status.snapshot(key)
                if reliable_offline(snapshot):
                    continue
                with m.lock:
                    worker = m.workers.get(key)
                    retiring = any(
                        (
                            w.streamer["id"] == key
                            or w.streamer.get("anchor_id") == streamer.get("anchor_id")
                        )
                        and alive(w)
                        for w in m.retiring
                    )
                if retiring or (
                    worker
                    and (
                        alive(worker)
                        or getattr(worker, "retry_at", 0) > time.monotonic()
                    )
                ):
                    continue
                owner = object()
                if not m.capacity.try_acquire(key, owner):
                    continue
                try:
                    if worker is None:
                        worker = self.worker_factory(m, streamer)
                        with m.lock:
                            m.workers[key] = worker
                    self.waiting.pop(key, None)
                    worker.start(owner)
                except BaseException:
                    m.capacity.release(key, owner)
                    raise
            # Waiting is a gift-only gap; never changes normal online samples.
            for key in self.waiting:
                worker = m.workers.get(key)
                if m.live_status.live_room(key) and not (
                    worker and worker.retry_at > time.monotonic()
                ):
                    self.capture(key, "waiting_capacity", "等待礼物名额")
        finally:
            m.settings_lock.release()

    def configure(self, max_rooms):
        if type(max_rooms) is not int or not 1 <= max_rooms <= 5:
            raise ValueError("礼物并发保护值应为1至5")
        m = self.monitor
        with m.settings_lock:
            if m.stop_event.is_set():
                raise RuntimeError("程序正在退出")
            m.db.set_setting("collection", {"max_rooms": max_rooms})
            m.capacity.configure(max_rooms)
            with m.lock:
                running = [w for w in m.workers.values() if alive(w)]
            for worker in running[max_rooms:]:
                worker.close()
            self.reconcile()
            m.cache_at = 0
        return self.snapshot()

    def set_enabled(self, identifier, enabled):
        m = self.monitor
        with m.settings_lock:
            m.db.set_enabled(identifier, enabled)
            if not enabled:
                with m.lock:
                    worker = m.workers.pop(identifier, None)
                if worker:
                    self._retire([worker])
                self.capture(identifier, None)
            self.refresh_members()
            m.sync_live_status()
            self.reconcile()
            m.cache_at = 0

    def set_gift_enabled(self, identifier, enabled):
        m = self.monitor
        with m.settings_lock:
            m.db.set_gift_enabled(identifier, enabled)
            if not enabled:
                with m.lock:
                    worker = m.workers.pop(identifier, None)
                if worker:
                    self._retire([worker])
                self.capture(identifier, None)
                self.waiting.pop(identifier, None)
            self.refresh_members()
            self.reconcile()
            m.cache_at = 0

    def refresh_members(self):
        self.monitor.db.capture_heartbeat(
            [
                s["id"]
                for s in self.monitor.db.streamers()
                if s["enabled"] and s.get("gift_enabled")
            ]
        )
