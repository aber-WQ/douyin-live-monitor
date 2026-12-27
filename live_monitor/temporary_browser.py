"""Shared, short-lived interactive browser ownership; never a collection browser."""
from contextlib import contextmanager
import json
import os
import socket
import subprocess
import time

import requests
import websocket

from .paths import browser_executable
from .process_lifecycle import BrowserJob


def present_window(command, target):
    window=command('Browser.getWindowForTarget',{'targetId':target})['windowId']
    command('Browser.setWindowBounds',{'windowId':window,'bounds':{'windowState':'normal'}})
    command('Browser.setWindowBounds',{'windowId':window,'bounds':{'left':40,'top':40,'width':1000,'height':700}})
    command('Target.activateTarget',{'targetId':target})
    bounds=command('Browser.getWindowBounds',{'windowId':window}).get('bounds',{})
    return {k:bounds[k] for k in ['left','top','width','height','windowState'] if k in bounds}


@contextmanager
def interactive_browser(profile,url,cancelled,on_started,on_finished):
    """Close the owned CDP browser/job even if inspection or cancellation fails."""
    connection=process=job=None
    try:
        if cancelled.is_set():raise RuntimeError('临时验证已取消')
        profile.mkdir(parents=True,exist_ok=True)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        startup=None
        if os.name=='nt':
            startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=1
        try:
            executable = browser_executable()
        except FileNotFoundError:
            from .browser_setup import prepare_browser
            executable = prepare_browser(cancelled)
        if cancelled.is_set():
            raise RuntimeError("临时验证已取消")
        process=subprocess.Popen([executable,f'--user-data-dir={profile}',f'--remote-debugging-port={port}',
            '--remote-debugging-address=127.0.0.1','--no-first-run','--no-default-browser-check',
            '--window-position=40,40','--window-size=1000,700','--new-window',url],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,startupinfo=startup)
        on_started(process.pid);job=BrowserJob(process)
        deadline=time.monotonic()+30;version=None
        with requests.Session() as local:
            local.trust_env=False
            while not cancelled.wait(1) and time.monotonic()<deadline:
                try:version=local.get(f'http://127.0.0.1:{port}/json/version',timeout=2).json();break
                except (requests.RequestException,ValueError):pass
        if not version:raise RuntimeError('临时验证窗口未能启动或已取消')
        connection=websocket.create_connection(version['webSocketDebuggerUrl'],timeout=5,suppress_origin=True)
        request_id=0
        def command(method,params=None):
            nonlocal request_id
            request_id+=1;identifier=request_id
            connection.send(json.dumps({'id':identifier,'method':method,'params':params or {}}))
            while True:
                response=json.loads(connection.recv())
                if response.get('id')==identifier:
                    if 'error' in response:raise RuntimeError('临时浏览器命令未完成')
                    return response.get('result',{})
        yield command,version
    finally:
        try:
            if connection:
                try:connection.send(json.dumps({'id':999999,'method':'Browser.close'}))
                except (OSError,websocket.WebSocketException):pass
                finally:connection.close()
        finally:
            try:
                if process:
                    try:process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        if job:job.close()
                        else:process.terminate()
                        process.wait(timeout=5)
            finally:
                if job:job.close()
                on_finished()
