"""Loopback-only pet preview service and safe AI command boundary."""
from __future__ import annotations
import argparse
import json
import mimetypes
from pathlib import Path
import threading
import queue
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, unquote
from .pet_model import PetModel, ALIASES, STAGE_TIMES, TIMES

ROOT=Path(__file__).resolve().parent.parent
WEB=ROOT/'pet'
FULLSCREEN_SPIN_UNAVAILABLE='全屏转圈暂不可用，动画正在重做；其他动作可正常使用'


class PetService:
    def __init__(self, integrated=False, on_open_chat=None):
        self.model=PetModel()
        self.integrated=integrated
        self.on_open_chat=on_open_chat
        self.stop_event=threading.Event()
        self.server=None
        self._threads=[]
        self._native=False
        self._last_seen=-100.0
        self.fullscreen=False
        self.native_requests=queue.Queue(maxsize=16)
        self.native_camera=None
        self.stage_origin_x=self.model.x
        self.reduced_motion=False
        self.stage_notice='';self.stage_notice_until=0.

    @property
    def online(self):
        return self._native or time.monotonic()-self._last_seen<3

    @property
    def url(self):
        return 'http://127.0.0.1:%d/' % self.server.server_address[1] if self.server else ''

    def snapshot(self, viewed=False):
        if viewed:
            self._last_seen=time.monotonic()
        state = self.model.snapshot()
        offset = state['x'] - self.stage_origin_x
        available = .92-self.stage_origin_x if offset >= 0 else self.stage_origin_x-.08
        # Project the entire reachable path onto the stage, including its last step.
        stage_x = offset * min(.6, .25/max(.01, available)) if self.fullscreen else 0.
        return dict(state, integrated=self.integrated, online=self.online, fullscreen=self.fullscreen,
                    stageX=stage_x,
                    reducedMotion=self.reduced_motion,stageNotice=self.stage_notice if time.monotonic()<self.stage_notice_until else '')

    def set_fullscreen(self,value):
        if type(value)is not bool:raise ValueError("展示模式必须是布尔值")
        entering=value and not self.fullscreen
        self.fullscreen=value
        self.model.durations = STAGE_TIMES if value else TIMES
        if entering:self.stage_origin_x=self.model.x
        if value:
            with self.model.lock:
                queued=[item for item in self.model.queue if ALIASES.get(item[0],item[0])!='spin']
                self.model.queue.clear();self.model.queue.extend(queued)
                if self.model.mode=='spin':
                    self.model.camera.interrupt();self.model._start('idle')

    def request_native(self,command):
        try:self.native_requests.put_nowait(command);return True
        except queue.Full:return False

    def command(self, payload, source='user'):
        if not isinstance(payload,dict):raise ValueError('指令必须是对象')
        # The controller clock and native/HTTP inputs share this boundary.
        with self.model.lock:
            result=self._command(payload,source)
            if self.fullscreen and not result.get('ok'):
                self.stage_notice=result.get('reason','动作未执行');self.stage_notice_until=time.monotonic()+2
            return result

    def _command(self,payload,source):
        if self.fullscreen and (payload.get('type')=='action'and ALIASES.get(payload.get('action'),payload.get('action'))=='spin'
                or payload.get('type')=='gesture'and payload.get('event')=='spin'):
            return {'ok':False,'reason':FULLSCREEN_SPIN_UNAVAILABLE}
        if payload.get('type')=='open_chat':
            if source!='user' or self.on_open_chat is None:
                return {'ok':False,'reason':'独立预览未连接 Coco 主聊天窗口'}
            self.on_open_chat()
            return {'ok':True}
        if source=='ai' and not self.online:
            return {'ok':False,'reason':'桌宠未显示，未播放动作'}
        if self.fullscreen and self.model.mode=='jump' and (payload.get('type')in ('action','quiet')
                or payload.get('type')=='pointer'and payload.get('event')in ('poke','pet','grab')):
            return {'ok':False,'reason':'正在起跳或落地，请站稳后再试；未排队'}
        return self.model.command(payload, source)

    def feed(self, event):
        kind=event.get('type')
        with self.model.lock:
            if kind=='tool_call':
                self.model.status='正在处理任务'
            elif kind=='error':
                self.model.status='任务遇到问题'
            elif kind=='done':
                self.model.status=''

    def start(self, port=0):
        if self.server:
            return self.url
        service=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def trusted(self):
                host=self.headers.get('Host','')
                valid={'127.0.0.1:%d'%self.server.server_address[1], 'localhost:%d'%self.server.server_address[1]}
                origin=self.headers.get('Origin')
                return host in valid and (not origin or origin in {'http://'+h for h in valid})

            def send_json(self, code, data):
                raw=json.dumps(data,ensure_ascii=False).encode('utf8');self.send_response(code)
                self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(raw)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(raw)

            def do_GET(self):
                if not self.trusted():
                    self.send_error(403);return
                route=urlsplit(self.path).path
                if route=='/api/state':
                    self.send_json(200,service.snapshot(viewed=True));return
                if route=='/api/events':
                    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Cache-Control','no-store');self.end_headers()
                    self.connection.settimeout(2)
                    try:
                        while not service.stop_event.wait(1/20):
                            raw=json.dumps(service.snapshot(viewed=True),ensure_ascii=False)
                            self.wfile.write(('data: '+raw+'\n\n').encode('utf8'));self.wfile.flush()
                    except (BrokenPipeError,ConnectionResetError,TimeoutError,OSError):
                        pass
                    return
                relative='index.html' if route in ('/','/pet') else unquote(route).lstrip('/')
                target=(WEB/relative).resolve()
                if not target.is_relative_to(WEB.resolve()) or not target.is_file() or target.suffix.lower() not in ('.html','.js','.css','.png','.json','.mjs','.cjs','.wasm','.task'):
                    self.send_error(404);return
                if target.suffix.lower()in('.cjs','.wasm','.task')and not target.is_relative_to((WEB/'vendor/mediapipe').resolve()):
                    self.send_error(404);return
                raw=target.read_bytes();self.send_response(200);mime='text/javascript'if target.suffix in('.mjs','.cjs')else'application/wasm'if target.suffix=='.wasm'else mimetypes.guess_type(str(target))[0]or'application/octet-stream';self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(raw)))
                self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; media-src 'self' blob:; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
                self.send_header('Permissions-Policy','camera=(self), microphone=()')
                self.send_header('X-Content-Type-Options','nosniff');self.send_header('Cache-Control','no-cache');self.end_headers();self.wfile.write(raw)

            def do_POST(self):
                if not self.trusted() or self.headers.get('X-Coco-Pet')!='1':
                    self.send_error(403);return
                if urlsplit(self.path).path!='/api/command':
                    self.send_error(404);return
                try:
                    length=int(self.headers.get('Content-Length','0'))
                    if length<=0 or length>4096:
                        raise ValueError('请求大小无效')
                    payload=json.loads(self.rfile.read(length))
                    if not isinstance(payload,dict):
                        raise ValueError('请求必须是对象')
                    result=service.command(payload)
                    self.send_json(200,dict(result,snapshot=service.snapshot(viewed=True)))
                except (ValueError,TypeError):
                    self.send_json(400,{'ok':False,'reason':'指令格式或参数无效'})
        self.server=ThreadingHTTPServer(('127.0.0.1',int(port)),Handler)
        self.server.daemon_threads=True
        self.stop_event.clear()
        def clock():
            previous=time.monotonic()
            while not self.stop_event.wait(1/30):
                now=time.monotonic()
                if self.online:
                    self.model.tick(now-previous)
                previous=now
        for fn,name in [(self.server.serve_forever,'pet-http'),(clock,'pet-clock')]:
            t=threading.Thread(target=fn,name=name,daemon=True);t.start();self._threads.append(t)
        return self.url

    def stop(self):
        if self.native_camera:self.native_camera.stop()
        self.fullscreen=False
        self.stop_event.set()
        if self.server:
            self.server.shutdown();self.server.server_close();self.server=None
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(2)
        self._threads.clear()


def main():
    parser=argparse.ArgumentParser(description='Coco 桌宠：独立模式不调用任何模型，不读取模型凭据')
    parser.add_argument('--port',type=int,default=17797)
    parser.add_argument('--desktop',action='store_true')
    args=parser.parse_args();service=PetService()
    if not (WEB / "assets" / "manifest.json").is_file():
        parser.exit(2, "请先在 pet/assets/ 中安装桌宠素材。\n")
    print(service.start(args.port),flush=True)
    try:
        if args.desktop:
            import tkinter as tk
            from .pet_window import PetWindow
            root=tk.Tk();root.withdraw();window=PetWindow(root,service)
            root.protocol('WM_DELETE_WINDOW',root.destroy)
            window.on_hide=root.destroy
            root.mainloop()
        else:
            while not service.stop_event.wait(1):
                pass
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()


if __name__=='__main__':
    main()
