"""One owned signing process, serialized requests and a fresh VM per calculation."""
import atexit,json,queue,subprocess,threading
from .paths import ASSETS,node_executable
from .process_lifecycle import BrowserJob


class SigningWorker:
    def __init__(self):
        self.lock=threading.Lock();self.process=None;self.reader=None;self.job=None;self.sequence=0;self.launches=0

    def _start(self):
        self.responses=queue.Queue()
        process=subprocess.Popen([node_executable(),'--max-old-space-size=64',str(ASSETS/'sign.js'),'--server'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
          stderr=subprocess.DEVNULL,text=True,encoding='utf-8',bufsize=1,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.process=process
        self.launches+=1
        try:self.job=BrowserJob(process)
        except Exception:
            process.terminate();process.wait(3);self.process=None;raise
        responses=self.responses
        def read():
            try:
                for line in process.stdout:
                    try:responses.put(json.loads(line))
                    except ValueError:responses.put(None)
            finally:responses.put(None)
        self.reader=threading.Thread(target=read,name='signature-reader',daemon=True);self.reader.start()

    def calculate(self,mode,argument,user_agent):
        if not self.lock.acquire(timeout=15):raise RuntimeError('签名服务繁忙')
        try:
            if not self.process or self.process.poll() is not None:self._stop();self._start()
            self.sequence+=1
            try:
                self.process.stdin.write(json.dumps({'id':self.sequence,'mode':mode,'argument':argument,'userAgent':user_agent})+'\n');self.process.stdin.flush()
                response=self.responses.get(timeout=12)
                if not response or response.get('id')!=self.sequence or not response.get('result'):raise RuntimeError('签名计算失败')
                return response['result']
            except (OSError,queue.Empty,RuntimeError):
                self._stop();raise RuntimeError('签名服务需要重试') from None
        finally:self.lock.release()

    def _stop(self):
        process,self.process=self.process,None
        if self.job:self.job.close();self.job=None
        if process:
            if process.poll() is None:process.terminate()
            try:process.wait(3)
            except subprocess.TimeoutExpired:process.kill();process.wait(3)
            if process.stdin:
                try:process.stdin.close()
                except OSError:pass
            if self.reader:self.reader.join(2)
            if process.stdout:process.stdout.close()
        self.reader=None

    def close(self):
        with self.lock:self._stop()

    def statistics(self):
        process=self.process
        running=bool(process and process.poll() is None)
        return {'process_running':running,'pid':process.pid if running else None,'launches':self.launches,
            'reader_alive':bool(self.reader and self.reader.is_alive()),'requests':self.sequence}


signer=SigningWorker()
atexit.register(signer.close)
