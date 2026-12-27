"""Per-machine encrypted session storage and an isolated interactive login browser."""

import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import threading
import time
import uuid

import requests

from .temporary_browser import interactive_browser, present_window
from .sources import AccountHTTPDeferred, DouyinClient, USER_AGENT


_KEEP_PROFILE = object()


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect(data, decrypt=False):
    if os.name != "nt":
        raise RuntimeError("便携版登录会话仅支持 Windows")
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    api = ctypes.windll.crypt32
    api.CryptProtectData.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    api.CryptProtectData.restype = wintypes.BOOL
    api.CryptUnprotectData.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    api.CryptUnprotectData.restype = wintypes.BOOL
    ctypes.windll.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    ctypes.windll.kernel32.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        success = api.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    else:
        success = api.CryptProtectData(ctypes.byref(source), "DouyinMonitor", None, None, None, 1, ctypes.byref(target))
    if not success:
        raise OSError("无法读取此电脑上的登录会话，请重新登录")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(target.data, ctypes.c_void_p))


class AuthManager:
    def __init__(self, directory, on_change):
        self.directory = Path(directory) / "auth"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "session.bin"
        self.lock = threading.RLock()
        self.on_change = on_change
        self.material = None
        self.state = "missing"
        self.message = "登录抖音后接收直播礼物消息"
        self.last_checked = None
        self.generation = 0
        self.login_thread = None
        self.cancel_login = threading.Event()
        self.closed = threading.Event()
        self.show_login = threading.Event()
        self.login_window = None
        self.login_pid=None;self.login_launches=0
        self.login_last_pid=None;self.login_last_started_at=None;self.login_last_finished_at=None
        self.empty_profile_id = uuid.uuid4().hex
        self.logging_out = False
        if self.path.exists():
            try:
                self.material = json.loads(protect(self.path.read_bytes(), decrypt=True))
                if not isinstance(self.material,dict) or not isinstance(self.material.get('cookie'),str):
                    raise ValueError('登录资料格式不正确')
                self._profile_for_id(self.material.get('profile_id'))
                self.state = "checking"
                self.message = "正在检查已保存的登录会话"
            except (OSError, ValueError):
                self.material = None
                self.state = "expired"
                self.message = "请在这台电脑上重新登录抖音"

    def status(self):
        with self.lock:
            return {"state": self.state, "message": self.message, "last_checked": self.last_checked, "generation": self.generation,
                    'window':dict(self.login_window) if self.login_window else None,
                    'has_saved_session':bool(self.material or self.path.exists())}

    def credentials(self):
        with self.lock:
            if not self.material or self.state in {"expired", "missing"}:
                return "", USER_AGENT
            return self.material["cookie"], self.material.get("user_agent", USER_AGENT)

    def browser_statistics(self):
        with self.lock:return {'pid':self.login_pid,'launches':self.login_launches,
            'login_thread_alive':bool(self.login_thread and self.login_thread.is_alive()),'scope':'temporary_login_only',
            'last_pid':self.login_last_pid,'last_started_at':self.login_last_started_at,'last_finished_at':self.login_last_finished_at}

    def browser_profile(self):
        with self.lock:
            profile_id=self.material.get('profile_id') if self.material else self.empty_profile_id
        return self._profile_for_id(profile_id)

    def _profile_for_id(self, profile_id):
        if profile_id is not None and (not isinstance(profile_id,str) or not re.fullmatch(r'[0-9a-f]{32}',profile_id)):
            raise ValueError('登录浏览器资料标识无效，请重新登录')
        fingerprint = hashlib.sha256((platform.node()+os.environ.get('USERNAME','')).encode()).hexdigest()[:16]
        return self.directory/'browser'/(fingerprint+'-'+profile_id if profile_id else fingerprint)

    def save(self, cookies, user_agent, profile_id=_KEEP_PROFILE):
        if profile_id is _KEEP_PROFILE:
            with self.lock:
                profile_id=self.material.get('profile_id') if self.material else None
        self._profile_for_id(profile_id)  # Validate before persisting any route.
        # Cookie attributes and values are encrypted; browser profiles stay local.
        selected = [c for c in cookies if (c.get("domain", "").lstrip(".") == "douyin.com" or c.get("domain", "").endswith(".douyin.com")) and (c.get("expires", -1) <= 0 or c["expires"] > time.time())]
        if not any(c.get("name") in {"sessionid", "sessionid_ss"} for c in selected):
            raise ValueError("尚未检测到抖音登录会话")
        cookie = "; ".join(f"{c['name']}={c['value']}" for c in selected)
        expiries = [c["expires"] for c in selected if c["name"] in {"sessionid", "sessionid_ss"} and c.get("expires", -1) > 0]
        material = {"cookie": cookie, "browser_cookies":selected,"user_agent": user_agent, "saved_at": time.time(), "expires_at": max(expiries) if expiries else None}
        if profile_id:
            material['profile_id']=profile_id
        encrypted = protect(json.dumps(material).encode())
        temporary = self.path.with_suffix(".tmp")
        temporary.write_bytes(encrypted)
        temporary.replace(self.path)
        with self.lock:
            self.material = material
            self.state = "valid"
            self.message = "登录正常"
            self.last_checked = time.time()
            self.generation += 1
        self.on_change()

    def verify(self):
        with self.lock:
            if self.state == "logging_in" or not self.material:
                return self.status()
            material_reference = self.material
            generation = self.generation
            material = dict(material_reference)
        expires = material.get("expires_at")
        client = None
        try:
            if expires and expires < time.time():valid=False
            else:
                client=DouyinClient(material["cookie"],material["user_agent"])
                http=getattr(self,'http_data',None)
                if http:http.bind_account(client,'auth',generation=generation)
                valid=client.session_valid()
        except (requests.RequestException, ValueError):
            valid = None
        finally:
            if client:client.close()
        with self.lock:
            # An older HTTP check must not replace the status of an interactive
            # login or invalidate a different account saved while it was waiting.
            if self.state == 'logging_in' or self.material is not material_reference or self.generation != generation:
                return self.status()
            previous = self.state
            self.last_checked = time.time()
            if valid is True:
                self.state, self.message = "valid", "登录正常"
            elif valid is False:
                self.state, self.message = "expired", "登录已失效，请重新登录以恢复礼物监控"
            elif self.state != "expired":
                self.state, self.message = "unknown", "暂时无法确认登录状态，正在重试"
            changed = previous != self.state
            # A network check becoming uncertain does not replace credentials.
            # Only an actual loss/recovery of usable authentication advances the
            # collector generation; otherwise healthy sockets must keep running.
            if changed and (previous == 'expired' or self.state == 'expired'):
                self.generation += 1
        if changed:
            self.on_change()
        return self.status()

    def begin_login(self, url="https://live.douyin.com/", new_profile=False):
        with self.lock:
            if self.logging_out:
                raise RuntimeError('正在退出登录，请稍后重试')
            if self.login_thread and self.login_thread.is_alive():
                self.show_login.set()
                return self.status()
            self.cancel_login.clear()
            self.show_login.set()
            self.login_window = None
            self.state = "logging_in"
            self.message = "请在独立窗口登录新账号，原统计会保留" if new_profile else "请在打开的抖音窗口中完成登录"
            arguments=(url,uuid.uuid4().hex) if new_profile else (url,)
            self.login_thread = threading.Thread(target=self._login, args=arguments, daemon=True, name="douyin-login")
            self.login_thread.start()
        return self.status()

    def logout(self):
        with self.lock:
            if self.logging_out:
                raise RuntimeError('正在退出登录，请稍后重试')
            self.logging_out=True
            self.cancel_login.set()
            thread=self.login_thread
        try:
            if thread and thread is not threading.current_thread():
                thread.join(timeout=35)
                if thread.is_alive():
                    raise RuntimeError('登录窗口尚未退出，请关闭窗口后重试')
            with self.lock:
                self.path.unlink(missing_ok=True)
                self.path.with_suffix('.tmp').unlink(missing_ok=True)
                self.material=None
                # Archived profiles stay on disk, but neither collection nor
                # the next login may reuse their still-authenticated cookies.
                self.empty_profile_id=uuid.uuid4().hex
                self.state='missing'
                self.message='已退出本程序登录，主播列表和统计已保留'
                self.last_checked=None
                self.login_window=None
                self.generation+=1
            self.on_change()
            return self.status()
        finally:
            with self.lock:self.logging_out=False

    present_login_window=staticmethod(present_window)

    def _login(self, url="https://live.douyin.com/", profile_id=_KEEP_PROFILE):
        def started(pid):
            with self.lock:
                self.login_pid=pid;self.login_launches+=1;self.login_last_pid=pid
                self.login_last_started_at=time.time();self.login_last_finished_at=None
        def finished():
            with self.lock:self.login_pid=None;self.login_last_finished_at=time.time()
        try:
            if profile_id is _KEEP_PROFILE:
                with self.lock:profile_id=self.material.get('profile_id') if self.material else self.empty_profile_id
            with interactive_browser(self._profile_for_id(profile_id),url,self.cancel_login,started,finished) as (command,version):
                opened_at=time.monotonic();deadline=opened_at+600
                while not self.cancel_login.is_set() and time.monotonic()<deadline:
                    pages=[p for p in command('Target.getTargets').get('targetInfos',[]) if p.get('type')=='page']
                    primary=next((p for p in pages if p.get('url','').startswith('https://live.douyin.com/')),pages[0] if pages else None)
                    if self.show_login.is_set() and primary and primary.get('targetId'):
                        self.show_login.clear()
                        try:
                            bounds=self.present_login_window(command,primary['targetId'])
                            with self.lock:self.login_window=bounds
                        except (OSError,RuntimeError,ValueError,KeyError):
                            with self.lock:self.login_window={'error_type':'WindowPresentationError'}
                    blocked=any('验证码' in p.get('title','') or '安全验证' in p.get('title','') for p in pages)
                    ready=any(p.get('title') and p.get('url','').startswith('https://') for p in pages)
                    if blocked or not ready or time.monotonic()-opened_at<3:
                        if blocked:
                            with self.lock:self.message='请在浏览器中手动完成直播页面验证'
                        if self.cancel_login.wait(1):break
                        continue
                    cookies=command('Storage.getCookies').get('cookies',[])
                    selected=[c for c in cookies if c.get('domain','').lstrip('.')=='douyin.com' or c.get('domain','').endswith('.douyin.com')]
                    if any(c.get('name') in {'sessionid','sessionid_ss'} for c in selected):
                        cookie='; '.join(f"{c['name']}={c['value']}" for c in selected)
                        agent=version.get('User-Agent',USER_AGENT);client=DouyinClient(cookie,agent)
                        retry=3
                        try:
                            http=getattr(self,'http_data',None)
                            if http:http.bind_account(client,'auth')
                            valid=client.session_valid()
                        except AccountHTTPDeferred as error:
                            valid=None;retry=max(retry,error.retry_seconds)
                        except (requests.RequestException,ValueError):
                            valid=None
                        finally:client.close()
                        if valid is True:self.save(selected,agent,profile_id=profile_id);return
                        with self.lock:self.message='已检测到会话，正在确认登录是否完成'
                        if self.cancel_login.wait(min(retry,max(0,deadline-time.monotonic()))):break
                    elif self.cancel_login.wait(3):break
                with self.lock:
                    self.state='missing' if not self.material else 'checking';self.message='登录已取消，可点击重新登录'
        except Exception as error:
            with self.lock:
                self.state='missing' if not self.material else 'unknown'
                self.message=str(error) if isinstance(error,RuntimeError) else '登录窗口已关闭或连接中断，请重试'

    def stop(self, wait=True):
        self.closed.set()
        self.cancel_login.set()
        # A daemon login thread must finish its Browser.close/finally cleanup
        # before the parent exits, otherwise its Chromium can outlive the app.
        thread = self.login_thread
        if wait and thread and thread is not threading.current_thread():
            thread.join(timeout=35)

