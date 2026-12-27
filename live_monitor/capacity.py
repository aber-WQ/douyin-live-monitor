"""Cancelable collection leases; replacing a worker never overlaps its socket."""
import threading


class CollectionCapacity:
    def __init__(self, limit=5):
        self.condition=threading.Condition()
        self.active={}
        self.limit=limit

    def try_acquire(self,identifier,owner):
        """Nonblocking reservation for the shared ordered gift dispatcher."""
        if owner is None:return False
        with self.condition:
            if self.active.get(identifier) is owner:return True
            if identifier in self.active or len(self.active)>=self.limit:return False
            self.active[identifier]=owner
            return True

    def release(self, identifier, owner):
        with self.condition:
            if identifier in self.active and self.active[identifier] is owner:
                del self.active[identifier]
                self.condition.notify_all()

    def configure(self, limit):
        with self.condition:
            self.limit=limit
            self.condition.notify_all()

    def count(self):
        with self.condition:
            return len(self.active)
