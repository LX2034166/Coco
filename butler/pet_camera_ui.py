"""Project-owned native camera controls; no browser window."""
import base64,io,tkinter as tk
from PIL import Image,ImageTk


class CameraPanel:
    def __init__(self,root,camera):
        self.camera=camera;self.win=tk.Toplevel(root);self.win.withdraw();self.win.title('Coco · 摄像头手势控制')
        self.win.configure(bg='#f0efff');self.win.resizable(False,False)
        self.label=tk.Label(self.win,bg='#e5e5fa',width=40,height=12);self.label.pack(padx=14,pady=(14,8))
        self.detail=tk.StringVar(value='摄像头未开启')
        tk.Label(self.win,textvariable=self.detail,bg='#f0efff',fg='#56527a',wraplength=320,justify='left').pack(padx=14,pady=6)
        bar=tk.Frame(self.win,bg='#f0efff');bar.pack(pady=8)
        for text,cmd in [('开启',camera.start),('校准起跳',camera.calibrate),('关闭',camera.stop)]:
            tk.Button(bar,text=text,command=cmd,bg='#dedcff',fg='#3d3b68',relief='flat',padx=12).pack(side='left',padx=4)
        self.instructions=tk.Label(self.win,text='',bg='#f0efff',fg='#74708e',justify='left')
        self.instructions.pack(padx=14,pady=(4,14))
        self._instructions(False)
        self.win.protocol('WM_DELETE_WINDOW',self.close);self.preview=None;self.data=None

    def show(self):self.win.deiconify();self.win.lift()
    def close(self):self.camera.stop();self.win.withdraw()
    def hide(self):self.win.withdraw()

    def _instructions(self,fullscreen):
        circle='全屏转圈暂不可用（动画重做中）'if fullscreen else'食指画圈：桌宠转圈'
        self.instructions.configure(text='握拢→张开：全屏  ·  张开→握拢：桌宠\n'+circle+'\n掌心朝上四指勾起：跳跃\n画面仅在本机内存处理，不录制、不上传')

    def update(self,data,fullscreen=False):
        self._instructions(fullscreen)
        self.detail.set(self.camera.detail)
        if data is not None and data is not self.data:
            self.data=data
            try:self.preview=Image.open(io.BytesIO(base64.b64decode(data['preview']))).convert('RGB')
            except (ValueError,OSError,KeyError,TypeError):self.preview=None
            if self.preview is not None:
                self.photo=ImageTk.PhotoImage(self.preview,master=self.win);self.label.configure(image=self.photo,width=320,height=240)
            else:self.label.configure(image='',width=40,height=12)
        if not self.camera.active and self.camera.process is None:
            self.preview=None;self.data=None;self.label.configure(image='',width=40,height=12)
