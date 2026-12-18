"""Local, deterministic pet controller. No model/network calls; all state is bounded."""
from __future__ import annotations
from collections import deque
import math
import random
import threading
from .pet_camera import CameraControl

ACTIONS = ('idle', 'walk', 'run', 'wave', 'heart', 'jump', 'spin', 'peace', 'sleep', 'wake')
ALIASES = {'待机':'idle','走路':'walk','跑步':'run','挥手':'wave','比心':'heart','跳高高':'jump','转圈圈':'spin','比耶':'peace','睡觉':'sleep','醒来':'wake'}
TIMES = {'wave':.88,'heart':1.62,'jump':1.55,'spin':1.04,'peace':1.46,'poke':.65,'pet':1.3,'landing':.8,'dizzy':1.5}
STAGE_TIMES = dict(TIMES, wave=1.65)
BUSY = {'drag', 'fall', 'landing', 'dizzy'}


def finite(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('需要有限数字')
    return max(low, min(high, float(value)))


class PetModel:
    def __init__(self, seed=7):
        self.lock = threading.RLock()
        self.random = random.Random(seed)
        self.clock = 0.0
        self.x, self.y = .72, 0.0
        self.vx = self.vy = 0.0
        self.mode, self.age, self.facing = 'idle', 0.0, 1
        self.durations = TIMES
        self.target = None
        self.queue = deque(maxlen=4)
        self.events = deque(maxlen=40)
        self.sequence = 0
        self.roam = 'calm'
        self.next_auto = 18.0
        self.quiet_until = 0.0
        self.bubble, self.bubble_until = '', 0.0
        self.status = ''
        self.look = 0.0
        self.head_spring = self.head_speed = 0.0
        self.hair_spring = self.hair_speed = 0.0
        self.last_touch = -10.0
        self.drop_impact = 0.0
        self.release_speed = 0.0
        self.landing_kind = 'normal'
        self.air_phase, self.phase_age = '', 0.0
        self.drag_vx = self.drag_vy = 0.0
        self.drag_at = 0.0
        self.lean = self.lean_speed = 0.0
        self.ceiling = .62
        self.jump_power = 1.
        self.camera = CameraControl(self)

    def _event(self, kind):
        self.sequence += 1
        self.events.append({'id':self.sequence, 'kind':kind, 'time':round(self.clock,3)})

    def _enter(self, mode):
        self.mode, self.age = mode, 0.0
        self._event(mode)

    def _start(self, action, target=None):
        if action == 'wake':
            action = 'idle'
        if action=='jump':self.jump_power=self.camera.power if self.camera.controlled=='jump'else 1.
        if action in ('walk','run'):
            self.target = finite(target if target is not None else (.14 if self.x>.5 else .86), .08, .92)
        else:
            self.target = None
        self._enter(action)

    def command(self, payload, source='user'):
        with self.lock:
            if not isinstance(payload, dict):
                raise ValueError('指令必须是对象')
            kind = payload.get('type')
            if kind in ('camera','gesture'):return self.camera.command(payload,source)
            if source=='user'and(kind in ('action','quiet','reset')or kind=='pointer'and payload.get('event')in ('grab','poke','pet')):
                self.camera.interrupt()
            if source=='ai'and self.camera.controlled:return {'ok':False,'reason':'用户正在使用摄像头控制，未排队'}
            if kind == 'action':
                action = ALIASES.get(payload.get('action'),payload.get('action'))
                if action not in ACTIONS:
                    raise ValueError('未知动作')
                target = payload.get('target')
                if target is not None:
                    target = finite(target,.08,.92)
                if self.mode in BUSY:
                    return {'ok':False,'reason':'正在被拖拽或落地，未执行；不会稍后偷偷重放'}
                if source == 'ai' and self.mode not in ('idle','sleep','walk','run'):
                    if len(self.queue)==self.queue.maxlen:
                        return {'ok':False,'reason':'动作队列已满，未执行'}
                    self.queue.append((action,target))
                    return {'ok':True,'queued':True}
                self.queue.clear()
                self._start(action,target)
            elif kind == 'pointer':
                event = payload.get('event')
                if event == 'grab':
                    self.queue.clear();self.target=None;self.vx=self.vy=0
                    self.drag_vx=self.drag_vy=0.;self.drag_at=self.clock
                    self.ceiling=finite(payload.get('ceiling',.62),.12,.8)
                    self._enter('drag')
                elif event == 'drag':
                    if self.mode!='drag':
                        return {'ok':False,'reason':'没有拎起'}
                    x=finite(payload.get('x'),.08,.92);y=finite(payload.get('y'),0,self.ceiling)
                    elapsed=max(.016,self.clock-self.drag_at)
                    self.drag_vx=.45*self.drag_vx+.55*max(-1.5,min(1.5,(x-self.x)/elapsed))
                    self.drag_vy=.45*self.drag_vy+.55*max(-1.5,min(1.5,(y-self.y)/elapsed))
                    self.x,self.y,self.drag_at=x,y,self.clock
                elif event == 'drop':
                    if self.mode!='drag':
                        return {'ok':False,'reason':'没有拎起'}
                    self.vx=finite(payload.get('vx',0),-.6,.6);self.vy=finite(payload.get('vy',0),-1.2,1.2)
                    self.release_speed=math.hypot(self.vx,self.vy)
                    self.air_phase='rise'if self.vy>.10 else'apex'if self.vy>-.10 else'descend'
                    self.phase_age=0.;self._enter('fall');self._event('air_'+self.air_phase)
                elif event in ('poke','pet'):
                    if self.mode in BUSY:
                        return {'ok':False,'reason':'正在拖拽或落地'}
                    if self.clock-self.last_touch<.28:
                        return {'ok':False,'reason':'触摸冷却'}
                    self.last_touch=self.clock;self.queue.clear();self.target=None
                    self.head_speed += (-10 if event=='poke' else 7)
                    self._enter(event)
                    self.bubble='哎呀，轻一点～' if event=='poke' else '嗯，喜欢这样摸摸。'
                    self.bubble_until=self.clock+2.5
                elif event == 'look':
                    self.look=finite(payload.get('x'),-1,1)
                else:
                    raise ValueError('未知指针事件')
            elif kind == 'say':
                text=payload.get('text')
                if not isinstance(text,str) or not text.strip() or len(text)>240:
                    raise ValueError('气泡文本须为1到240字')
                self.bubble=text.strip();self.bubble_until=self.clock+max(3,min(12,len(text)/12));self._event('say')
            elif kind == 'roam':
                if payload.get('value') not in ('off','calm','free'):
                    raise ValueError('闲逛档位无效')
                self.roam=payload['value'];self.next_auto=self.clock+12
                if self.roam=='off' and self.mode in ('walk','run'):
                    self._start('idle')
            elif kind == 'quiet':
                seconds=finite(payload.get('seconds',60),0,86400)
                self.quiet_until=self.clock+seconds;self.queue.clear()
                if self.mode not in BUSY:
                    self._start('idle')
            elif kind == 'reset':
                self.queue.clear();self.x,self.y=.72,0.;self.vx=self.vy=0;self.status='';self.bubble='';self.quiet_until=0
                self.drag_vx=self.drag_vy=self.lean=self.lean_speed=0.;self.air_phase='';self._start('idle')
            else:
                raise ValueError('未知指令类型')
            self.next_auto=max(self.next_auto,self.clock+12)
            return {'ok':True,'state':self.mode}

    def tick(self, dt):
        with self.lock:
            dt=finite(dt,0,.05);self.clock+=dt;self.age+=dt
            mode=self.mode
            if mode=='drag':
                self.drag_vx*=math.exp(-dt*7);self.drag_vy*=math.exp(-dt*7)
            self.lean_speed+=(-self.drag_vx*6-self.lean)*65*dt-self.lean_speed*12*dt
            self.lean=max(-7,min(7,self.lean+self.lean_speed*dt))
            if mode in ('walk','run'):
                delta=(self.target or self.x)-self.x
                self.facing=1 if delta>=0 else -1
                speed=.08 if mode=='walk' else .18
                self.x+=max(-speed*dt,min(speed*dt,delta))
                if abs(delta)<.004 or self.age>12:
                    self._start('idle')
            elif mode=='fall':
                self.vy-=1.8*dt;self.y+=self.vy*dt;self.x+=self.vx*dt
                if self.y>self.ceiling:
                    self.y=self.ceiling;self.vy=min(self.vy,0.)
                phase='rise'if self.vy>.10 else'apex'if self.vy>-.10 else'descend'
                if phase!=self.air_phase:
                    self.air_phase=phase;self.phase_age=0.;self._event('air_'+phase)
                else:self.phase_age+=dt
                if self.x<.08 or self.x>.92:
                    self.x=max(.08,min(.92,self.x));self.vx*=-.25
                if self.y<=0:
                    self.y=0.;self.drop_impact=abs(self.vy);self.vx=self.vy=0
                    hard=self.release_speed>1.0 and self.drop_impact>1.0
                    self.landing_kind='hard'if hard else'soft'if self.drop_impact<.36 else'normal'
                    self._enter('dizzy'if hard else'landing')
            elif mode in self.durations and not(mode=='spin'and self.camera.controlled=='spin')and self.age>=(.28 if mode=='landing'and self.landing_kind=='soft'else self.durations[mode]):
                if self.queue:
                    action,target=self.queue.popleft();self._start(action,target)
                else:
                    self._start('idle')
            self.camera.tick(dt)
            if self.mode=='idle' and self.clock>=self.next_auto and self.clock>=self.quiet_until:
                self.next_auto=self.clock+self.random.uniform(16,30)
                if self.roam=='free' or (self.roam=='calm' and self.random.random()<.3):
                    self._start('walk',self.random.uniform(.14,.86))
            if self.clock>=self.bubble_until:
                self.bubble=''
            target=self.look*.7+(math.sin(self.clock*1.5)*.22)
            if self.mode=='pet': target+=1.6
            if self.mode=='sleep': target+=3
            self.head_speed+=(target-self.head_spring)*70*dt-self.head_speed*12*dt
            self.head_spring+=self.head_speed*dt
            hair_target=math.sin(self.clock*1.8)*.45-self.head_speed*.08
            self.hair_speed+=(hair_target-self.hair_spring)*42*dt-self.hair_speed*10*dt
            self.hair_spring+=self.hair_speed*dt
            self.head_spring=max(-3,min(4,self.head_spring));self.hair_spring=max(-3,min(3,self.hair_spring))

    def pose(self):
        breath=math.sin(self.clock*1.8)
        bounce=math.sin(min(1,self.age/.65)*math.pi)*-5 if self.mode=='poke' else 0
        arm=math.sin(self.age*8)*1.2 if self.mode=='pet' else 0
        return [{'name':n,'angle':a,'dy':dy,'sy':sy}for n,a,dy,sy in [
            ('hair',self.hair_spring,-breath*.6+bounce,1),
            ('legR',0,0,1),('legL',0,0,1),
            ('body',0,-breath*.7+bounce,1+breath*.002),
            ('armR',-arm,-breath*.7+bounce,1),('armL',arm,-breath*.7+bounce,1),
            ('head',self.head_spring,-breath+bounce,1)]]

    def snapshot(self):
        with self.lock:
            state={'time':round(self.clock,3),'state':self.mode,'age':round(self.age,3),
                    'x':self.x,'y':self.y,'facing':self.facing,'head':self.head_spring,'hair':self.hair_spring,
                    'bubble':self.bubble,'status':self.status,'roam':self.roam,'quiet':self.clock<self.quiet_until,
                    'vx':self.vx,'vy':self.vy,'airPhase':self.air_phase,'phaseAge':self.phase_age,
                    'dragVx':self.drag_vx,'dragVy':self.drag_vy,'lean':self.lean,'landingKind':self.landing_kind,
                    'camera':self.camera.snapshot(),'pose':self.pose(),'queue':len(self.queue),'eventId':self.sequence,'events':list(self.events)[-8:]}
            state['jumpPower']=self.jump_power if self.mode=='jump'else None
            from .pet_feedback import presentation
            state['feedback']=presentation(state)
            return state
