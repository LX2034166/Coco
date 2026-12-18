"""Leased local gesture input. Stores controls, never camera frames or landmarks."""
import math


def number(value,low,high):
    if isinstance(value,bool)or not isinstance(value,(int,float))or not math.isfinite(value):raise ValueError('Invalid gesture number')
    return max(low,min(high,float(value)))


class CameraControl:
    def __init__(self,model):
        self.model=model;self.enabled=False;self.client='';self.sequence=-1
        self.deadline=0.;self.user_until=0.;self.motion_at=0.
        self.controlled='';self.phase='off';self.turn=0.;self.returning=False;self.power=1.

    def interrupt(self):
        self.user_until=self.model.clock+1.2;self.controlled='';self.returning=False
        if self.enabled:self.phase='blocked'

    def stop_motion(self):
        if self.controlled=='spin':self.returning=True
        elif self.controlled=='prepare':self.controlled=''
        self.phase='waiting'if self.enabled else'off'

    def command(self,payload,source):
        m=self.model
        if source!='user':return {'ok':False,'reason':'摄像头只能由用户在本地开启'}
        client=payload.get('client')
        if not isinstance(client,str)or not 3<=len(client)<=80 or not all(c.isascii()and(c.isalnum()or c in '-_')for c in client):raise ValueError('Invalid camera client')
        kind,event=payload['type'],payload.get('event')
        if kind=='camera'and event=='enable':
            if self.enabled and m.clock<self.deadline and client!=self.client:return {'ok':False,'reason':'另一个窗口正在使用摄像头控制，请先关闭它'}
            self.stop_motion();self.enabled=True;self.client=client;self.sequence=-1;self.deadline=m.clock+1.5;self.phase='waiting';m.queue.clear();m.next_auto=m.clock+12
            return {'ok':True,'state':m.mode}
        if not self.enabled or client!=self.client:return {'ok':False,'reason':'摄像头控制会话已结束'}
        if kind=='camera'and event=='disable':
            self.enabled=False;self.stop_motion();return {'ok':True,'state':m.mode}
        if kind!='gesture':raise ValueError('Unknown camera event')
        sequence=payload.get('seq')
        if type(sequence)is not int or not 0<=sequence<2**31:raise ValueError('Invalid gesture sequence')
        if sequence<=self.sequence:return {'ok':False,'reason':'过期的手势指令已丢弃'}
        if event not in ('status','spin','prepare','jump','stop'):raise ValueError('Unknown gesture event')
        delta=number(payload.get('delta',0),-.8,.8)if event=='spin'else 0
        power=number(payload.get('power',1),.45,1)if event=='jump'else 1
        label=payload.get('phase','waiting')
        if label not in ('waiting','point','calibrating','ready','spin','jump','blocked'):raise ValueError('Unknown gesture phase')
        self.sequence=sequence;self.deadline=m.clock+1.5;m.next_auto=m.clock+12
        blocked=m.clock<self.user_until or m.mode in ('drag','fall','landing','dizzy','sleep','jump')
        if event=='status':
            if self.controlled=='prepare'and label!='ready':self.stop_motion()
            self.phase='blocked'if blocked else label
            return {'ok':True,'applied':False,'state':m.mode}
        if event=='stop':self.stop_motion();return {'ok':True,'state':m.mode}
        if blocked:return {'ok':True,'applied':False,'reason':'鼠标、睡眠或正在进行的跳跃优先','state':m.mode}
        m.queue.clear();m.target=None
        if event=='spin':
            if self.controlled!='spin':self.turn=0.;m._enter('spin')
            self.controlled='spin';self.returning=False;self.turn+=delta/(2*math.pi);self.motion_at=m.clock;self.phase='spin'
        elif event=='prepare':
            if self.returning:return {'ok':True,'applied':False,'state':m.mode}
            if self.controlled!='prepare':m._start('idle')
            self.controlled='prepare';self.phase='ready'
        else:
            self.controlled='jump';self.returning=False;self.power=power;self.phase='jump';m._start('jump')
        return {'ok':True,'applied':True,'state':m.mode}

    def tick(self,dt):
        m=self.model
        if self.enabled and m.clock>self.deadline:self.enabled=False;self.stop_motion()
        if self.controlled=='spin':
            if m.mode!='spin':self.controlled='';self.returning=False;return
            if m.clock-self.motion_at>.40:self.returning=True
            if self.returning:
                difference=round(self.turn)-self.turn;step=1.35*dt
                if abs(difference)<=step:self.turn=round(self.turn);self.controlled='';self.returning=False;m._start('idle')
                else:self.turn+=math.copysign(step,difference)
        elif self.controlled=='jump'and m.mode!='jump':self.controlled='';self.phase='waiting'if self.enabled else'off'

    def snapshot(self):
        asset=None
        if self.controlled=='spin'and self.model.mode=='spin':asset='spin-%d.png'%(math.floor((self.turn%1)*8+.5)%8)
        elif self.controlled=='prepare'and self.model.mode=='idle':asset='feedback-v3-landing-0.png'
        return {'enabled':self.enabled,'phase':self.phase,'controlled':self.controlled,'asset':asset,'turn':self.turn%1,
                'returning':self.returning,'jumpPower':self.power if self.controlled=='jump'and self.model.mode=='jump'else None,
                'blocked':self.model.clock<self.user_until or self.model.mode in ('drag','fall','landing','dizzy','sleep','jump')}
