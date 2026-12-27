"""Small failure domains for periodic work and ordered graceful shutdown."""

import logging
import threading
import time

log = logging.getLogger(__name__)


class TaskHealth:
    def __init__(self):
        self.lock = threading.Lock()
        self.records = {}

    def call(self, name, callback, *args, **kwargs):
        try:
            result = callback(*args, **kwargs)
        except Exception as error:
            with self.lock:
                row = self.records.setdefault(name, {})
                count = row.get("consecutive", 0) + 1
                row.update(
                    error=type(error).__name__,
                    failed_at=time.time(),
                    consecutive=count,
                    failures=row.get("failures", 0) + 1,
                )
            if count == 1 or count % 30 == 0:
                log.exception("Task failed: %s", name)
            return None
        with self.lock:
            row = self.records.setdefault(name, {})
            row.update(success_at=time.time(), error=None, consecutive=0)
        return result

    def snapshot(self):
        with self.lock:
            return {name: dict(row) for name, row in self.records.items()}


class Shutdown:
    """Keep the first failure and finish unrelated cleanup before propagating it."""

    def __init__(self):
        self.errors = []

    def step(self, name, callback, *args, **kwargs):
        try:
            return callback(*args, **kwargs)
        except Exception as error:
            self.errors.append(error)
            log.exception("Shutdown step failed: %s", name)

    def join(self, thread, seconds):
        if thread is threading.current_thread():
            return
        self.step("join", thread.join, timeout=seconds)
        if thread.is_alive() is True:
            self.errors.append(TimeoutError(f"后台任务没有按时退出 {thread.name}"))
            log.error("Timeout joining %s", thread.name)

    def finish(self):
        if self.errors:
            first = self.errors[0]
            for error in self.errors[1:]:
                first.add_note(type(error).__name__)
            raise first
