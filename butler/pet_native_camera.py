"""Managed native-camera subprocess; bounded latest-frame mailbox, never webview."""
from pathlib import Path
import json,subprocess,sys,threading,time,uuid,math
from .pet_service import FULLSCREEN_SPIN_UNAVAILABLE
ROOT=Path(__file__).resolve().parents[1]


class NativeCamera:
    def __init__(self,service):
        self.service=service;self.process=None;self.client='native-'+uuid.uuid4().hex;self.seq=0
        self.latest=None;self.pending=[];self.lock=threading.Lock();self.active=False
        self.detail='摄像头未开启';self.started=0.;self.received=0.;self.heartbeat=0.;self.generation=0

    def start(self):
        if self.process is not None:return
        self.generation+=1;generation=self.generation;self.started=self.received=time.monotonic();self.detail='正在启动本地摄像头识别…'
        executable=Path(sys.executable)
        if executable.name.lower()=='pythonw.exe':executable=executable.with_name('python.exe')
        try:
            self.process=subprocess.Popen([str(executable),'-m','butler.pet_capture_worker'],cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                text=True,encoding='utf8',bufsize=1,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except OSError as error:
            self.detail='无法启动摄像头进程：'+str(error);return
        process=self.process
        def read():
            try:
                for _ in range(2160000):  # A child session has a finite message budget.
                    line=process.stdout.readline(400001)
                    if not line:break
                    if len(line)>400000:raise ValueError('camera message too large')
                    data=json.loads(line)
                    if not isinstance(data,dict):raise ValueError('camera message must be an object')
                    if data.get('type')=='result':
                        if not isinstance(data.get('detail'),str)or not isinstance(data.get('events',[]),list):raise ValueError('invalid camera result')
                        for item in data.get('events',[])[:12]:
                            if not isinstance(item,dict):raise ValueError('invalid camera event')
                            if item.get('event')=='spin'and (type(item.get('delta'))not in (int,float)or not math.isfinite(item['delta'])):raise ValueError('invalid camera angle')
                            if item.get('event')=='fullscreen'and type(item.get('value'))is not bool:raise ValueError('invalid view event')
                    with self.lock:
                        if generation!=self.generation:return
                        self.received=time.monotonic()
                        if data.get('type')=='result':
                            self.latest=data
                            for item in data.get('events',[])[:12]:
                                if item.get('event')=='spin'and self.pending and self.pending[-1].get('event')=='spin':
                                    self.pending[-1]['delta']=max(-.8,min(.8,self.pending[-1]['delta']+item['delta']))
                                else:self.pending.append(item)
                            self.pending=self.pending[-12:]
                        else:self.pending.append(data);self.pending=self.pending[-12:]
            except (ValueError,OSError,TypeError):pass
            finally:
                with self.lock:
                    if generation==self.generation:self.pending=(self.pending+[dict(type='error',detail='摄像头进程已退出')])[-12:]
        threading.Thread(target=read,name='pet-camera-reader',daemon=True).start()

    def send(self,data):
        if self.process and self.process.poll()is None:
            try:self.process.stdin.write(json.dumps(data)+'\n');self.process.stdin.flush()
            except (OSError,ValueError):pass

    def calibrate(self):self.send(dict(calibrate=True))

    def update(self,fullscreen=False):
        if not self.process:return None
        now=time.monotonic()
        with self.lock:pending=self.pending;self.pending=[];latest=self.latest
        for item in pending:
            kind=item.get('type')
            if kind=='error':self.stop(item.get('detail','识别失败'));return None
            if kind=='ready':
                result=self.service.command(dict(type='camera',event='enable',client=self.client))
                if not result['ok']:self.stop(result.get('reason','摄像头被占用'));return None
                self.active=True;self.detail='识别已开启；起跳前请校准'
            elif self.active:
                if item.get('event')=='fullscreen':self.service.set_fullscreen(item['value'])
                else:
                    try:self._gesture(item)
                    except (ValueError,TypeError,KeyError):
                        self.stop('摄像头数据无效，已释放控制');return None
        if latest:self.detail=latest['detail']
        spin_unavailable=self.service.fullscreen and latest is not None and latest.get('phase')=='spin'
        if spin_unavailable:self.detail=FULLSCREEN_SPIN_UNAVAILABLE
        if self.active and now-self.heartbeat>.3:
            self._gesture(dict(event='status',phase='waiting'if spin_unavailable else latest.get('phase','waiting')if latest else'waiting'))
            self.send(dict(blocked=self.service.snapshot()['camera']['blocked'],fullscreen=fullscreen));self.heartbeat=now
        if now-self.received>(5 if self.active else 25):self.stop('摄像头响应超时，已释放控制')
        return latest

    def _gesture(self,item):
        self.seq+=1
        return self.service.command(dict(item,type='gesture',client=self.client,seq=self.seq))

    def stop(self,detail='摄像头已关闭'):
        self.generation+=1
        process=self.process;self.process=None
        if process:
            try:
                if process.poll()is None:
                    process.stdin.write('{"stop":true}\n');process.stdin.flush();process.wait(timeout=.3)
            except (OSError,ValueError,subprocess.TimeoutExpired):
                if process.poll()is None:process.terminate()
            try:process.wait(timeout=1)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=1)
            for stream in (process.stdin,process.stdout):
                if stream:stream.close()
        if self.active:self.service.command(dict(type='camera',event='disable',client=self.client))
        self.active=False;self.latest=None;self.pending=[];self.detail=detail
