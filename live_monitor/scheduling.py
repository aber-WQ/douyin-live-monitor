"""Independent, non-overlapping timers. Network jobs cannot stall local samples."""
import logging
import threading


class PeriodicTask:
    def __init__(self,name,interval,callback,stop):
        self.interval,self.callback,self.stop=interval,callback,stop
        self.thread=threading.Thread(target=self.run,name=name,daemon=True)

    def start(self):self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:self.callback()
            except Exception:logging.getLogger(__name__).exception('Scheduled task failed: %s',self.thread.name)
            self.stop.wait(self.interval)
