"""Threshold crossings only. No chat, gift payloads or sender IDs in dashboard frames."""

from collections import deque
from threading import Lock
import time


class WatchSignals:
    def __init__(self, db):
        self.lock = Lock()
        self.db = db
        self.config = db.setting("watch_rules", {}) or {}
        self.windows = {}
        self.events = {}

    def configure(self, config):
        with self.db.lock, self.db.connection:
            self.db.set_setting("watch_rules", config)
            with self.lock:
                self.config = config
                self.windows.clear()
                self.events.clear()

    def message(self, identifier, room, text, now):
        rules = self.config
        threshold = rules.get("mentions")
        term = rules.get("keyword")
        if not (rules.get("enabled") and threshold and term and term in text):
            return
        with self.lock:
            if self.config is not rules:
                return
            current = self.windows.get(identifier)
            if not current or current[0] != str(room):
                current = self.windows[identifier] = (
                    str(room),
                    deque(maxlen=threshold),
                )
            q = current[1]
            while q and q[0] <= now - 60:
                q.popleft()
            if len(q) < threshold and len(q) + 1 == threshold:
                self.events[identifier, "mentions"] = (str(room), now, threshold)
            q.append(now)

    def gift(self, identifier, room, diamonds):
        with self.lock:
            limit = self.config.get("gift")
            if self.config.get("enabled") and limit and diamonds >= limit:
                self.events[identifier, "gift"] = (str(room), time.time(), diamonds)

    def flags(self, row, now):
        with self.lock:
            values = {}
            for kind in ("gift", "mentions"):
                event = self.events.get((row["id"], kind))
                if (
                    event
                    and event[0] == str(row.get("room_id"))
                    and 0 <= now - event[1] < 30
                ):
                    values[kind] = event[1:]
            return {"watch_signals": values} if values else {}

    def forget(self, identifier):
        with self.lock:
            self.windows.pop(identifier, None)
            for kind in ("gift", "mentions"):
                self.events.pop((identifier, kind), None)
