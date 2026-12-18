"""Illustration stage with quiet controls and continuous local presence."""
from pathlib import Path
import math,time
from PIL import Image,ImageOps,ImageTk,ImageDraw,ImageFilter,ImageEnhance
import tkinter as tk
from .pet_presence import Presence,smooth
from .pet_bubble import font
from .pet_rig import WaveRig,jump_motion,jump_character
ASSETS=Path(__file__).resolve().parents[1]/'pet/assets/normal'


class StageRenderer:
    def __init__(self,size):
        self.size=size;self.sprite_size=(640,960);self.cache={}
        self.background=ImageOps.fit(Image.open(ASSETS/'background.png').convert('RGB'),size,method=Image.Resampling.LANCZOS).convert('RGBA')
        self.background=ImageEnhance.Color(self.background.filter(ImageFilter.GaussianBlur(2))).enhance(.65)
        self.background=Image.blend(self.background,Image.new('RGBA',size,'#ccc7df'),.23)
        self.zoom=1.;self.look=0.;self.character_image=None;self.character_rect=None
        atlas=Image.open(ASSETS/'atlas.png').convert('RGBA');w,h=atlas.size
        self.poses=[]
        for i in range(16):
            x,y=i%4,i//4
            im=atlas.crop((round(x*w/4),round(y*h/4),round((x+1)*w/4),round((y+1)*h/4)))
            # Texture-atlas export only; keep generated RGBA and costume untouched.
            box=im.getchannel('A').point(lambda a:255 if a>160 else 0).getbbox()
            canvas=Image.new('RGBA',self.sprite_size)
            if box:
                crop=im.crop((max(0,box[0]-3),max(0,box[1]-3),min(im.width,box[2]+3),min(im.height,box[3]+3)))
                factor=900/(h/4)
                crop=crop.resize((round(crop.width*factor),round(crop.height*factor)),Image.Resampling.LANCZOS)
                canvas.alpha_composite(crop,((640-crop.width)//2,930-crop.height))
            self.poses.append(canvas)
        for filename,indices in [('expressions.png',(8,9,10,11)),('movement.png',(12,13,14,15))]:
            sheet=Image.open(ASSETS/filename).convert('RGBA');sw,sh=sheet.size
            for n,index in enumerate(indices):
                x,y=n%2,n//2
                im=sheet.crop((round(x*sw/2)+4,round(y*sh/2)+4,round((x+1)*sw/2)-4,round((y+1)*sh/2)-4))
                box=im.getchannel('A').point(lambda a:255 if a>160 else 0).getbbox()
                if not box:raise ValueError('角色动作素材缺少可见像素')
                crop=im.crop(box);factor=900/(sh/2)
                crop=crop.resize((round(crop.width*factor),round(crop.height*factor)),Image.Resampling.LANCZOS)
                self.poses[index]=Image.new('RGBA',self.sprite_size)
                self.poses[index].alpha_composite(crop,((640-crop.width)//2,930-crop.height))
        im=Image.open(ASSETS/'idle.png').convert('RGBA')
        box=im.getchannel('A').point(lambda a:255 if a>160 else 0).getbbox();im=im.crop(box)
        im=ImageOps.contain(im,(620,900),Image.Resampling.LANCZOS)
        self.idle=Image.new('RGBA',self.sprite_size);self.idle.alpha_composite(im,((640-im.width)//2,930-im.height))
        relaxed=Image.open(ASSETS/'idle-relaxed-v2.png').convert('RGBA').crop(box).resize(im.size,Image.Resampling.LANCZOS)
        face=Image.new('RGBA',self.sprite_size);face.alpha_composite(relaxed,((640-im.width)//2,930-im.height))
        self.presence=Presence(face)
        with Image.open(ASSETS/'greeting.png') as sheet:
            self.wave_rig = WaveRig(self.idle, sheet.convert('RGBA'))
        self.walk_hits = False
        self.mirrored_hits = False
        self.reduced_motion=False;self.last_motion=None

    def _wave(self,age):
        return self.wave_rig.render(age,reduced=self.reduced_motion)

    def character(self,state):
        self.reduced_motion=state.get('reducedMotion',self.reduced_motion)
        mode=state['state'];age=state['age'];clock=state['time'];p=0.;dy=0.;roll=0.
        self.walk_hits = mode in ('walk', 'run')
        self.mirrored_hits = self.walk_hits and state['facing'] < 0
        camera=state.get('camera',{})
        if mode=='spin':
            # An old queued/desktop state must never revive the withdrawn turn atlas.
            im=self.presence.deform(self.idle,dict(state,state='idle'))
        elif mode in ('walk','run'):
            cycle=age*(2.8 if mode=='run'else 1.8);p=(math.sin(cycle*math.tau)+1)/2
            im=self.poses[12 if p<.5 else 13].copy();dy=-abs(math.sin(cycle*math.pi))*(12 if mode=='run'else 6)
            if state['facing']<0:im=ImageOps.mirror(im)
        elif mode=='jump':
            motion=jump_motion(age,state.get('jumpPower')or camera.get('jumpPower')or 1.)
            self.last_motion=motion
            # Flight has its own motion. A second full-body idle warp both changes
            # anatomical anchors and doubles per-frame work.
            base=self.presence.deform(self.idle,dict(state,state='idle',reducedMotion=True))
            im=jump_character(base,motion);dy=-motion['height']
        elif camera.get('controlled')=='prepare':
            im=jump_character(self.presence.deform(self.idle,state),dict(bend=18.,footLift=0.))
        elif mode=='wave':
            im=self.presence.deform(self._wave(age),dict(state,state='idle'))
        elif mode in ('heart','peace','sleep'):
            i={'heart':9,'peace':10,'sleep':11}[mode]
            im=self.poses[i].copy()
        else:
            im=self.presence.deform(self.idle,dict(state,reducedMotion=self.reduced_motion))
            if mode in ('drag','fall','landing','dizzy'):
                dy=-min(80,state.get('y',0)*100);roll=state.get('lean',0)
        if roll:im=im.rotate(roll,Image.Resampling.BICUBIC,center=(320,700))
        return im,dy

    def render(self,state,progress=1.,chibi=None,origin=None):
        w,h=self.size;scene=self.background.copy();progress=max(0,min(1,progress));ease=1-(1-progress)**3
        # Reserve headroom for the full jump arc at maximum zoom.
        normal,dy=self.character(dict(state,stageLook=0. if self.reduced_motion else self.look));scale=min(h*.75/960,w*.8/640)*self.zoom
        normal=normal.resize((max(1,round(640*scale)),max(1,round(960*scale))),Image.Resampling.BICUBIC)
        travel=max(-.25,min(.25,state.get('stageX',0.)))
        end=(w*(.5+travel),h*.96)
        start=origin or(w*.72,h*.9)
        center=(start[0]+(end[0]-start[0])*ease,start[1]+(end[1]-start[1])*ease)
        factor=.28+.72*ease
        if progress<1:
            normal=normal.resize((max(1,round(normal.width*factor)),max(1,round(normal.height*factor))),Image.Resampling.BILINEAR)
            normal.putalpha(normal.getchannel('A').point(lambda a:round(a*ease)))
        left,top=round(center[0]-normal.width/2),round(center[1]-normal.height+dy*scale)
        self.character_image=normal;self.character_rect=(left,top,left+normal.width,top+normal.height)
        if progress>0:
            shadow=Image.new('RGBA',(max(1,round(250*scale)),max(1,round(48*scale))))
            d=ImageDraw.Draw(shadow);height=max(.25,1+dy/180)
            spread=.55+.45*height
            d.ellipse((shadow.width*(.5-.45*spread),shadow.height*(.5-.3*spread),shadow.width*(.5+.45*spread),shadow.height*(.5+.3*spread)),fill=(63,49,91,round(65*ease*height)))
            shadow=shadow.filter(ImageFilter.GaussianBlur(max(1,7*scale)))
            scene.alpha_composite(shadow,(round(center[0]-shadow.width/2),round(center[1]-30*scale)))
        scene.alpha_composite(normal,(left,top))
        if chibi is not None and progress<1:
            box=chibi.getbbox();q=chibi.crop(box)if box else chibi
            q=q.resize((max(1,round(q.width*(1+ease*1.8))),max(1,round(q.height*(1+ease*1.8)))),Image.Resampling.BILINEAR)
            q.putalpha(q.getchannel('A').point(lambda a:round(a*(1-ease))))
            scene.alpha_composite(q,(round(center[0]-q.width/2),round(center[1]-q.height)))
        return scene

    def feedback(self,scene,x,y,kind,age):
        if not 0<=age<.9:return scene
        overlay=Image.new('RGBA',self.size);draw=ImageDraw.Draw(overlay)
        fade=round(220*(1-age/.9));radius=10+age*24
        color=(168,127,190,fade)
        draw.ellipse((x-radius,y-radius,x+radius,y+radius),outline=color,width=2)
        if kind=='head':
            for dx,dy in ((-20,-16),(15,-25),(28,3)):
                cx,cy=x+dx,y+dy-age*16
                draw.polygon([(cx,cy-5),(cx+2,cy-1),(cx+5,cy),(cx+2,cy+1),(cx,cy+5),(cx-2,cy+1),(cx-5,cy),(cx-2,cy-1)],fill=(255,235,205,fade))
        label='摸摸头'if kind=='head'else'轻戳'
        face=font(max(14,round(self.size[1]*.018)));bounds=draw.textbbox((0,0),label,font=face)
        width=bounds[2]-bounds[0]+22;height=bounds[3]-bounds[1]+14
        left=max(6,min(self.size[0]-width-6,x+24));top=max(6,min(self.size[1]-height-6,y-42-age*12))
        draw.rounded_rectangle((left,top,left+width,top+height),radius=height/2,fill=(248,242,255,fade),outline=(205,183,219,fade))
        draw.text((left+11,top+7-bounds[1]),label,font=face,fill=(96,73,122,fade))
        return Image.alpha_composite(scene,overlay)

    def hit(self,x,y):
        if self.character_image is None:return None
        l,t,r,b=self.character_rect
        px,py=int(x-l),int(y-t)
        if not (0<=px<r-l and 0<=py<b-t):return None
        if self.character_image.getpixel((px,py))[3]<40:return None
        nx,ny=px/(r-l)*640,py/(b-t)*960
        if self.walk_hits:
            if self.mirrored_hits:
                nx = 640 - nx
            if ((nx-376)/57)**2 + ((ny-154)/71)**2 <= 1:
                return 'head'
            if ((nx-365)/66)**2 + ((ny-340)/125)**2 <= 1:
                return 'body'
            return None
        if 270<=nx<=395 and 55<=ny<=195:return 'head'
        if 265<=nx<=385 and 200<=ny<=545:return 'body'
        return None


class StageWindow:
    def __init__(self,root,service,size):
        self.service=service;self.size=size;self.renderer=StageRenderer(size)
        self.win=tk.Toplevel(root);self.win.withdraw();self.win.title('Coco · 冰晶庭院')
        self.win.overrideredirect(True);self.win.attributes('-topmost',True)
        self.win.geometry('%dx%d+0+0'%size);self.win.configure(bg='#e7eaff')
        self.canvas=tk.Canvas(self.win,highlightthickness=0,bg='#e7eaff');self.canvas.pack(fill='both',expand=True)
        self.item=self.canvas.create_image(0,0,anchor='nw');self.preview=self.canvas.create_image(size[0]-18,18,anchor='ne')
        self.win.bind('<Escape>',lambda _e:service.set_fullscreen(False))
        self.canvas.bind('<Button-1>',self._touch)
        self.canvas.bind('<Motion>',self._motion)
        self.canvas.bind('<Leave>',lambda _e:setattr(self.renderer,'look',0.))
        self.win.bind('<F8>',lambda _e:service.request_native('camera_preview'))
        self.win.bind('<F9>',lambda _e:service.request_native('calibrate'))
        self.win.bind('<F10>',lambda _e:service.request_native('camera_stop'))
        self.win.bind('<F1>',lambda _e:self._help())
        self.win.bind('<Home>',lambda _e:self._reset())
        self.win.bind('<F6>',lambda _e:self._calm())
        self.win.bind('<F7>',lambda _e:self._reduce_motion())
        self.canvas.bind('<Button-3>',self._menu)
        for key,action in [('1','wave'),('2','heart'),('3','jump'),('4','spin'),('5','peace'),('6','walk'),('7','run'),('8','sleep'),('9','wake')]:
            self.win.bind(key,lambda _e,a=action:self._action(a))
        self.visible=False;self.focused=False;self.opened=0.;self.controls_until=0.;self._stroke=None
        self.touch_feedback=None;self.notice='';self.notice_until=0.
        self.hint=self.canvas.create_text(size[0]/2,size[1]-24,text='Esc 返回桌宠 · 移到下沿显示控制 · 轻触头部摸摸',fill='#554966',font=('Microsoft YaHei UI',11))
        self.controls=[]
        actions=[('返回桌宠',lambda:service.set_fullscreen(False)),('动作 / 帮助',self._menu),
                 ('缩小',lambda:self._zoom(-.08)),('放大',lambda:self._zoom(.08)),
                 ('校准起跳',lambda:service.request_native('calibrate')),('关闭摄像头',lambda:service.request_native('camera_stop'))]
        for i,(label,fn) in enumerate(actions):
            x=size[0]/2+(i-2.5)*112;tag='control-%d'%i
            box=self.canvas.create_rectangle(x-52,size[1]-78,x+52,size[1]-42,fill='#f4f0fa',outline='#c2b2d0',tags=(tag,))
            text=self.canvas.create_text(x,size[1]-60,text=label,fill='#554966',font=('Microsoft YaHei UI',10),tags=(tag,))
            self.canvas.tag_bind(tag,'<Button-1>',lambda e,f=fn:(f(),'break')[-1])
            self.controls.extend((box,text))

    def _zoom(self,delta):self.renderer.zoom=max(.65,min(1.05,self.renderer.zoom+delta))

    def _help(self):
        self.notice='1 挥手 · 2 比心 · 3 跳跃 · 5 比耶 · 6 走路 · 7 跑步 · 8 睡觉 · 9 醒来\nHome 复位 · F6 安静 · F7 减少动态 · Esc 返回 · 转圈暂不可用'
        self.notice_until=time.monotonic()+8

    def _reset(self):
        self.renderer.zoom=1.;self.service.command(dict(type='reset'))
        self.service.stage_origin_x=self.service.model.x
        self.notice='已恢复位置和大小';self.notice_until=time.monotonic()+2

    def _calm(self):
        self.service.command(dict(type='roam',value='off'))
        self.notice='已关闭自动闲逛';self.notice_until=time.monotonic()+2

    def _reduce_motion(self):
        self.service.reduced_motion=not self.service.reduced_motion
        self.notice='已减少动态效果'if self.service.reduced_motion else'已恢复动态效果'
        self.notice_until=time.monotonic()+2

    def _menu(self,event=None):
        menu=tk.Menu(self.win,tearoff=False)
        if callable(getattr(self.service, 'on_open_desk', None)):
            def open_desk():
                self.service.set_fullscreen(False)
                self.service.on_open_desk()
            menu.add_command(label='Coco 的书桌', command=open_desk)
            menu.add_separator()
        for label,action in [('挥手  1','wave'),('比心  2','heart'),('跳跃  3','jump'),('比耶  5','peace'),('走路  6','walk'),('跑步  7','run'),('睡觉  8','sleep'),('醒来  9','wake')]:
            menu.add_command(label=label,command=lambda a=action:self._action(a))
        menu.add_command(label='转圈（暂不可用）',state='disabled');menu.add_separator()
        for label,fn in [('恢复位置和大小  Home',self._reset),('安静陪伴  F6',self._calm),('减少 / 恢复动态  F7',self._reduce_motion),('快捷键说明  F1',self._help)]:
            menu.add_command(label=label,command=fn)
        try:menu.tk_popup(event.x_root if event else self.win.winfo_pointerx(),event.y_root if event else self.win.winfo_pointery())
        finally:menu.grab_release();menu.destroy()

    def _action(self,action):
        result=self.service.command(dict(type='action',action=action))
        if not result['ok']:
            self.notice=result['reason'];self.notice_until=time.monotonic()+3

    def _motion(self,event):
        self.renderer.look=max(-1.,min(1.,(event.x-self.size[0]/2)/(self.size[0]*.35)))
        if event.y>self.size[1]-110:self.controls_until=time.monotonic()+2.5

    def _touch(self,event):
        if event.y>self.size[1]-90:return
        hit=self.renderer.hit(event.x,event.y)
        if hit:
            result=self.service.command(dict(type='pointer',event='pet'if hit=='head'else'poke'))
            if result['ok']:self.touch_feedback=(event.x,event.y,hit,time.monotonic())
            else:self.notice=result['reason'];self.notice_until=time.monotonic()+2

    def show(self):
        if not self.visible:
            self.visible=True;self.opened=time.monotonic();self.win.deiconify();self.win.lift();self.win.focus_force()

    def draw(self,state,progress,chibi,origin,preview=None):
        self.show();self.win.attributes('-alpha',max(.02,progress))
        self.last_image=self.renderer.render(state,progress,chibi,origin)
        if self.touch_feedback is not None:
            x,y,kind,started=self.touch_feedback;age=time.monotonic()-started
            if age<.9:self.last_image=self.renderer.feedback(self.last_image,x,y,kind,age)
            else:self.touch_feedback=None
        self.photo=ImageTk.PhotoImage(self.last_image,master=self.win);self.canvas.itemconfigure(self.item,image=self.photo)
        if preview is not None:
            self.preview_photo=ImageTk.PhotoImage(preview,master=self.win);self.canvas.itemconfigure(self.preview,image=self.preview_photo,state='normal')
        else:self.canvas.itemconfigure(self.preview,state='hidden')
        now=time.monotonic();notice=now<self.notice_until
        message=self.notice if notice else state.get('stageNotice','')
        self.canvas.itemconfigure(self.hint,text=message or'Esc 返回 · F1 帮助 · 右键动作菜单 · 轻触头部摸摸')
        controls=bool(message)or now<max(self.opened+5,self.controls_until,self.notice_until)
        for item in self.controls+[self.hint]:
            self.canvas.itemconfigure(item,state='normal'if controls else'hidden');self.canvas.tag_raise(item)

    def hide(self):
        self.visible=False;self.touch_feedback=None;self.notice_until=0.
        if self.win.winfo_exists():self.win.withdraw()
