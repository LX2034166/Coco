"""Native single-hand rules; frames and landmarks never leave the process."""
import math
import numpy as np


def features(lm, world, handedness='Right', aspect=4/3):
    if len(lm)!=21 or len(world)!=21:return None
    a=np.array([[p.x,p.y,p.z] for p in world],dtype=float)
    b=np.array([[p.x,p.y,p.z] for p in lm],dtype=float)
    if not np.isfinite(a).all() or not np.isfinite(b).all():return None
    def angle(i,j,k):
        u,v=a[i]-a[j],a[k]-a[j]
        return math.degrees(math.acos(float(np.clip(np.dot(u,v)/max(1e-12,np.linalg.norm(u)*np.linalg.norm(v)),-1,1))))
    normal=np.cross(a[5]-a[0],a[17]-a[0]);normal/=max(1e-12,np.linalg.norm(normal))
    pip=[angle(i,i+1,i+2)for i in (5,9,13,17)]
    curls=[float(np.clip((175-min(angle(0,i,i+1),p))/100,0,1))for i,p in zip((5,9,13,17),pip)]
    span=max(.025,float(np.linalg.norm((b[5,:2]-b[17,:2])*[aspect,1])))
    thumb=float(np.linalg.norm(a[4]-a[17])/max(1e-6,np.linalg.norm(a[5]-a[17])))
    return dict(curls=curls,normal=normal.tolist(),point=pip[0]>150 and curls[0]<.34 and all(c>.36 for c in curls[1:]),
                flat=all(p>155 for p in pip)and all(c<.48 for c in curls),handedness=handedness,span=span,
                thumb=thumb,tip=[(1-b[8,0])*aspect,b[8,1]],wrist=[b[0,0]*aspect,b[0,1]])


def circle_fit(points):
    if len(points)<8:return None
    p=np.array(points,dtype=float)
    a=np.column_stack((p[:,0],p[:,1],np.ones(len(p))))
    coeff,_,rank,_=np.linalg.lstsq(a,-np.sum(p*p,axis=1),rcond=None)
    if rank<3:return None
    center=-coeff[:2]/2;r2=float(np.dot(center,center)-coeff[2])
    if r2<=0:return None
    r=math.sqrt(r2);angles=np.unwrap(np.arctan2(p[:,1]-center[1],p[:,0]-center[0]));d=np.diff(angles)
    return dict(center=center,r=r,error=float(np.sqrt(np.mean((np.linalg.norm(p-center,axis=1)-r)**2))/r),
                sweep=float(np.sum(d)),consistency=float(abs(np.sum(d))/max(.001,np.sum(abs(d)))))


class NativeGestures:
    def __init__(self):
        self.reference=None;self.calibrate_after=None;self.calibrate_since=None
        self.flat_since=None;self.latched=True;self.prepared=False;self.curl_since=None;self.wrist=None
        self.points=[];self.circle=None;self.angle=0.;self.movement=0.;self.last_seen=0.;self.last_time=0.
        self.shape=None;self.shape_since=0.;self.mode_armed=None;self.mode_hand=None;self.mode_until=0.

    def calibrate(self,now):
        self.reference=None;self.calibrate_after=now+2.4;self.calibrate_since=None
        self.flat_since=None;self.latched=True;self.prepared=False

    def clear(self,events):
        if self.circle is not None or self.prepared:events.append(dict(event='stop'))
        self.circle=None;self.points=[];self.prepared=False;self.flat_since=None;self.curl_since=None

    def update(self,f,now,blocked=False,fullscreen=False):
        events=[];dt=max(.016,min(.2,now-self.last_time));self.last_time=now
        def result(phase,detail):return dict(events=events,phase=phase,detail=detail,calibrated=self.reference is not None)
        if f is None:
            if now-self.last_seen>.28:self.clear(events);self.shape=None;self.mode_armed=None
            return result('waiting','把一只手放到画面中央')
        self.last_seen=now
        if blocked:
            self.clear(events);self.shape=None;self.mode_armed=None
            return result('blocked','当前动作或鼠标优先，完成后重新摆手势')
        # Frontal palm opening/closing is separate from upward-facing jump.
        front=f['normal'][2]*(1 if f['handedness']=='Left'else-1)>.70 and abs(f['normal'][1])<.65
        shape='open'if front and f['flat']and f.get('thumb',2)>.9 else'closed'if front and all(c>.60 for c in f['curls'])else None
        if shape!=self.shape:self.shape=shape;self.shape_since=now
        if shape and now-self.shape_since>=.18 and now>=self.mode_until:
            if self.mode_hand!=f['handedness']:self.mode_armed=None;self.mode_hand=f['handedness']
            needed='open'if fullscreen else'closed'
            if shape==needed:self.mode_armed=needed
            elif self.mode_armed==needed:
                self.clear(events);events.append(dict(event='fullscreen',value=not fullscreen))
                self.mode_armed=None;self.mode_until=now+1.1
                return result('waiting','已切换展示模式')
        if front and shape:
            self.clear(events)
            return result('waiting','张开后握拢退出全屏'if fullscreen else'先握拢，再五指张开进入全屏')
        if self.calibrate_after is not None:
            if now<self.calibrate_after:return result('calibrating','掌心朝上，四指伸直：%d'%math.ceil(self.calibrate_after-now))
            if f['flat']and abs(f['normal'][1])>.25:
                if self.calibrate_since is None:self.calibrate_since=now
                if now-self.calibrate_since>=.28:
                    self.reference=dict(normal=f['normal'][:],curls=f['curls'][:],handedness=f['handedness'])
                    self.calibrate_after=None;self.latched=False;self.flat_since=now;self.wrist=f['wrist'][:]
            else:self.calibrate_since=None
            if self.calibrate_after is not None:return result('calibrating','掌心朝上略向镜头倾斜，保持四指伸直')
        if f['point']:
            if self.prepared:events.append(dict(event='stop'));self.prepared=False
            self.flat_since=None;self.curl_since=None
            self.points=[p for p in self.points if now-p[2]<1.6]+[(*f['tip'],now)];self.points=self.points[-48:]
            p=np.array(f['tip'])
            if self.circle is None:
                c=circle_fit([p[:2]for p in self.points])
                if c and f['span']*.35<c['r']<f['span']*3 and c['error']<.20 and abs(c['sweep'])>2.1 and c['consistency']>.82:
                    self.circle=c;self.angle=math.atan2(*(p-c['center'])[::-1]);self.movement=now
                    events.append(dict(event='spin',delta=math.copysign(.22,c['sweep'])))
                return result('point','食指画一段圆弧，控制转圈')
            c=self.circle;a=math.atan2(*(p-c['center'])[::-1]);d=math.atan2(math.sin(a-self.angle),math.cos(a-self.angle));self.angle=a
            if abs(np.linalg.norm(p-c['center'])-c['r'])>c['r']*.65:
                self.clear(events);return result('point','重新画一个小圆')
            if abs(d)>.018:self.movement=now;events.append(dict(event='spin',delta=max(-.65,min(.65,d))))
            if now-self.movement>.18:self.clear(events)
            return result('spin','跟随方向和速度转圈，停手回正')
        if self.circle is not None:self.clear(events)
        else:self.points=[]
        r=self.reference
        if not r:return result('waiting','张合手切换模式；起跳请先点击校准')
        if r['handedness']!=f['handedness']:
            self.clear(events);return result('waiting','换手后需要重新校准起跳')
        if np.dot(r['normal'],f['normal'])<=.68 or abs(f['normal'][1])<=.22:
            self.clear(events);return result('waiting','起跳请保持掌心朝上')
        delta=np.array(f['curls'])-r['curls'];mean=float(np.mean(delta))
        if all(delta<.13):
            self.curl_since=None
            if self.flat_since is None:self.flat_since=now
            if now-self.flat_since>.20:
                self.latched=False;self.wrist=f['wrist'][:]
                if not self.prepared:events.append(dict(event='prepare'));self.prepared=True
            return result('ready','四指同时向上勾起；伸直四指复位')
        self.flat_since=None
        if self.curl_since is None:self.curl_since=now-dt
        elapsed=now-self.curl_since;moved=np.linalg.norm(np.array(f['wrist'])-self.wrist)if self.wrist else 0
        if not self.latched and mean>.26 and sum(delta>.20)>=3 and elapsed<1 and moved<f['span']*.65:
            power=max(.45,min(1,.38+mean/max(.08,elapsed)*.18));events.append(dict(event='jump',power=power))
            self.latched=True;self.prepared=False;return result('jump','跳起来！落地并伸直四指后可再次起跳')
        return result('ready'if self.prepared else'waiting','四指伸直复位后，再一起勾起')
