"""Transparent, always-on-top native desktop view. Uses Coco's existing Tk loop."""
from __future__ import annotations
import logging,math,time,webbrowser,queue
import tkinter as tk
from PIL import ImageTk
from .pet_render import PetRenderer
from .pet_alpha import WindowsAlphaSurface,opaque_cutout
from .pet_bubble import CrystalBubble


class PetWindow:
    def __init__(self, root, service):
        self.root,self.service=root,service
        self.on_hide=None
        self.visible=False
        self._timer=None
        self._press=None
        self._dragging=False
        self._stroke=0
        self._last_pointer=None
        self._samples=[]
        from .pet_native_camera import NativeCamera
        from .pet_camera_ui import CameraPanel
        self.native_camera=NativeCamera(service);service.native_camera=self.native_camera
        self.camera_panel=CameraPanel(root,self.native_camera)
        self.stage=None;self.stage_progress=0.;self.stage_target=False;self.stage_time=time.monotonic()
        self.desktop_position=None;self.stage_origin=None;self.show_camera_preview=False
        self.size=(240,360)
        self.renderer=PetRenderer(self.size)
        self.win=tk.Toplevel(root);self.win.title('Coco 桌宠');self.win.overrideredirect(True)
        self.win.attributes('-topmost',True)
        self.key='#010203';self.win.configure(bg=self.key)
        self.canvas=tk.Canvas(self.win,width=240,height=360,bg=self.key,highlightthickness=0)
        self.canvas.pack();self.image_item=self.canvas.create_image(0,0,anchor='nw')
        self.alpha_surface=None;self.alpha_error=''
        try:self.alpha_surface=WindowsAlphaSurface(self.win,self.size)
        except OSError as error:self._alpha_fallback(error)
        self.win.bind('<Destroy>',self._destroy_alpha,add='+')
        self.canvas.bind('<ButtonPress-1>',self._down);self.canvas.bind('<B1-Motion>',self._move)
        self.canvas.bind('<ButtonRelease-1>',self._up);self.canvas.bind('<Motion>',self._hover)
        self.canvas.bind('<Double-Button-1>',lambda _e:self.service.command({'type':'open_chat'}))
        self.canvas.bind('<Button-3>',self._menu)
        self.win.bind('<Escape>',lambda _e:self.hide())
        self.speech=CrystalBubble(root);self.bubble=self.speech.win
        self.show()

    def _alpha_fallback(self,error):
        self.alpha_error=str(error)
        logging.getLogger(__name__).warning('Desktop per-pixel alpha unavailable: %s',error)
        if self.alpha_surface:self.alpha_surface.close();self.alpha_surface=None
        try:self.win.attributes('-transparentcolor',self.key)
        except tk.TclError:pass

    def _destroy_alpha(self,event):
        if event.widget==self.win and self.alpha_surface:
            self.alpha_surface.close();self.alpha_surface=None

    def _workarea(self):
        try:
            import ctypes
            from ctypes import wintypes
            r=wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030,0,ctypes.byref(r),0):
                return r.left,r.top,r.right-r.left,r.bottom-r.top
        except (OSError,AttributeError):pass
        return 0,0,self.root.winfo_screenwidth(),self.root.winfo_screenheight()-40

    def show(self):
        self.service.start();self.service._native=True;self.visible=True;self.win.deiconify()
        if self._timer is None:self._frame()

    def hide(self):
        self.native_camera.stop();self.camera_panel.hide();self.service.set_fullscreen(False)
        # Requests belong to this visible session; never replay camera startup on show().
        for _ in range(self.service.native_requests.maxsize):
            try:self.service.native_requests.get_nowait()
            except queue.Empty:break
        self._restore_desktop_position()
        if self.stage:self.stage.hide()
        self.stage_progress=0.;self.stage_target=False
        if self.service.snapshot()['state']=='drag':
            self.service.command({'type':'pointer','event':'drop','vx':0,'vy':0})
        self._press=None;self._dragging=False
        self.visible=False;self.service._native=False;self.win.withdraw();self.bubble.withdraw()
        if self._timer is not None:
            self.root.after_cancel(self._timer);self._timer=None
        if self.on_hide:self.on_hide()

    def _frame(self):
        try:self._draw_frame()
        except Exception as error:
            logging.getLogger(__name__).exception('Pet frame failed; returning to desktop')
            self.native_camera.stop('角色显示失败，摄像头已关闭')
            self.service.stage_notice='角色显示失败，已返回桌宠；可重新打开重试'
            self.service.stage_notice_until=time.monotonic()+5
            self.service.set_fullscreen(False);self._restore_desktop_position()
            self.stage_target=False;self.stage_progress=0.
            if self.stage:
                self.stage.hide()
                if not self.stage.win.winfo_exists():self.stage=None
            self.win.deiconify()
            self.service.model.status='角色显示失败，请重新打开重试'
            self.camera_panel.detail.set('角色显示失败，已停止动画。隐藏后重新显示可重试。')
            self.camera_panel.show()
            self.visible=False;self.service._native=False
            self._timer=None

    def _draw_frame(self):
        frame_started=time.monotonic()
        self._timer=None
        if not self.visible:return
        self._native_frame()
        state=self.service.snapshot();self.last_image=self.renderer.render(state)
        provider=getattr(self.service,'presence_provider',None)
        state['presence']=provider()if provider else'idle'
        if self._stage_frame(state):
            self._timer=self.root.after(max(8,33-round((time.monotonic()-frame_started)*1000)),self._frame);return
        x,y,w,h=self._workarea();left=round(x+state['x']*w-self.size[0]/2);top=round(y+h-680*self.renderer.scale-state['y']*h)
        self.win.geometry('%dx%d%+d%+d'%(*self.size,left,top))
        if self.alpha_surface:
            try:
                self.win.update_idletasks()
                self.alpha_surface.present(self.last_image,left,top)
            except OSError as error:self._alpha_fallback(error)
        if not self.alpha_surface:
            self.photo=ImageTk.PhotoImage(opaque_cutout(self.last_image),master=self.win)
            self.canvas.itemconfigure(self.image_item,image=self.photo)
        text=state['bubble']or state['status']
        if state['state']=='sleep'and not text:text='Z z z…'
        if text:
            bbox=self.last_image.getbbox()or(0,0,*self.size)
            pet_rect=(left+bbox[0],top+bbox[1],left+bbox[2],top+bbox[3])
            self.speech.show(text,pet_rect,(x,y,w,h))
        else:self.speech.hide()
        self._timer=self.root.after(40,self._frame)

    def _native_frame(self):
        for _ in range(16):
            try:command=self.service.native_requests.get_nowait()
            except queue.Empty:break
            if command=='camera_start':self.camera_panel.show();self._ensure_stage();self.native_camera.start()
            elif command=='camera_stop':self.native_camera.stop()
            elif command=='calibrate':self.native_camera.calibrate()
            elif command=='camera_preview':self.show_camera_preview=not self.show_camera_preview
            elif command=='fullscreen':self.service.set_fullscreen(True)
            elif command=='desktop':self.service.set_fullscreen(False)
            elif command.startswith('action:'):self.service.command(dict(type='action',action=command.split(':',1)[1]))
        data=self.native_camera.update(self.service.fullscreen)
        self.camera_panel.update(data,self.service.fullscreen)

    def _ensure_stage(self):
        if self.stage is not None and not self.stage.win.winfo_exists():self.stage=None
        if self.stage is None:
            from .pet_stage import StageWindow
            self.stage=StageWindow(self.root,self.service,(self.root.winfo_screenwidth(),self.root.winfo_screenheight()))

    def _restore_desktop_position(self):
        if self.desktop_position is not None:
            with self.service.model.lock:
                self.service.model.x,self.service.model.y=self.desktop_position
                self.service.model.queue.clear();self.service.model.target=None
                self.service.model.camera.interrupt();self.service.model._start('idle')
            self.desktop_position=None

    def _stage_frame(self,state):
        now=time.monotonic();dt=min(.1,now-self.stage_time);self.stage_time=now
        target=self.service.fullscreen
        if target!=self.stage_target:
            self.stage_target=target
            if target:
                self._ensure_stage()
                self.desktop_position=(state['x'],state['y'])
                self.stage_origin=(self.win.winfo_x()+self.size[0]/2,self.win.winfo_y()+self.size[1]-20)
                self.camera_panel.hide();self.speech.hide()
            else:
                self._restore_desktop_position()
                if self.native_camera.process:self.camera_panel.show()
        self.stage_progress=max(0,min(1,self.stage_progress+(dt/.36 if target else-dt/.36)))
        if self.stage_progress>0 and self.stage:
            self.win.withdraw();self.speech.hide()
            preview=self.camera_panel.preview if self.show_camera_preview and self.native_camera.active else None
            self.stage.draw(state,self.stage_progress,self.last_image,self.stage_origin,preview)
            return True
        if self.stage and self.stage.visible:self.stage.hide();self.win.deiconify()
        return False

    def _hit(self,event):
        return hasattr(self,'last_image')and 0<=event.x<self.size[0]and 0<=event.y<self.size[1]and self.last_image.getpixel((event.x,event.y))[3]>24

    def _down(self,event):
        if not self._hit(event):return
        state=self.service.snapshot();self._press=(event.x_root,event.y_root,state['x'],state['y'],time.monotonic());self._samples=[];self._dragging=False
        if state['state']in ('fall','landing','dizzy'):
            self.service.command({'type':'pointer','event':'grab'})
            self._dragging=True

    def _move(self,event):
        if not self._press:return
        px,py,x,y,started=self._press;dx,dy=event.x_root-px,event.y_root-py
        if not self._dragging and math.hypot(dx,dy)>7:
            self.service.command({'type':'pointer','event':'grab'});self._dragging=True
        if self._dragging:
            _,_,w,h=self._workarea();self.service.command({'type':'pointer','event':'drag','x':x+dx/w,'y':y-dy/h})
            self._samples.append((time.monotonic(),event.x_root,event.y_root));self._samples=self._samples[-6:]

    def _up(self,event):
        if not self._press:return
        if self._dragging:
            vx=vy=0.;_,_,w,h=self._workarea()
            if len(self._samples)>1 and time.monotonic()-self._samples[-1][0]<.12:
                a,b=self._samples[0],self._samples[-1];dt=max(.04,b[0]-a[0]);vx=(b[1]-a[1])/w/dt;vy=-(b[2]-a[2])/h/dt
            self.service.command({'type':'pointer','event':'drop','vx':vx,'vy':vy})
        else:self.service.command({'type':'pointer','event':'poke'})
        self._press=None;self._dragging=False

    def _hover(self,event):
        if self._press or not self._hit(event):return
        self.service.command({'type':'pointer','event':'look','x':(event.x-self.size[0]/2)/(self.size[0]/2)})
        now=time.monotonic()
        if self._last_pointer and now-self._last_pointer[2]<.16 and event.y<210:
            self._stroke+=math.hypot(event.x-self._last_pointer[0],event.y-self._last_pointer[1])
            if self._stroke>65:
                self.service.command({'type':'pointer','event':'pet'});self._stroke=0
        else:self._stroke=0
        self._last_pointer=(event.x,event.y,now)

    def _menu(self,event):
        menu=tk.Menu(self.win,tearoff=False)
        menu.add_command(label='打开 Coco 对话',command=lambda:self.service.command({'type':'open_chat'}))
        if callable(getattr(self.service, 'on_open_desk', None)):
            menu.add_command(label='Coco 的书桌', command=self.service.on_open_desk)
        for label,action in [('挥手','wave'),('比心','heart'),('跳高高','jump'),('转圈圈','spin'),('比耶','peace'),('散步','walk'),('跑步','run'),('睡觉','sleep'),('醒来','wake')]:
            menu.add_command(label=label,command=lambda a=action:self.service.command({'type':'action','action':a}))
        menu.add_separator()
        for label,value in [('自由闲逛','free'),('安静陪伴','calm'),('不闲逛','off')]:
            menu.add_command(label=label,command=lambda v=value:self.service.command({'type':'roam','value':v}))
        menu.add_command(label='安静15分钟',command=lambda:self.service.command({'type':'quiet','seconds':900}))
        menu.add_command(label='开启摄像头手势控制',command=lambda:self.service.request_native('camera_start'))
        menu.add_command(label='关闭摄像头手势控制',command=lambda:self.service.request_native('camera_stop'))
        menu.add_command(label='进入全屏角色模式',command=lambda:self.service.set_fullscreen(True))
        menu.add_command(label='打开动作调试页',command=lambda:webbrowser.open(self.service.url))
        menu.add_command(label='回到屏幕上',command=lambda:self.service.command({'type':'reset'}))
        menu.add_command(label='隐藏桌宠（托盘可重新打开）',command=self.hide)
        try:menu.tk_popup(event.x_root,event.y_root)
        finally:menu.grab_release()
