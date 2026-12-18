"""Coco speech bubble: B's faceted silhouette in A's pearl-lilac/champagne palette."""
from __future__ import annotations
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import logging,math,tkinter as tk
from PIL import Image,ImageChops,ImageDraw,ImageFilter,ImageFont,ImageTk
from .pet_alpha import WindowsAlphaSurface,opaque_cutout

TEXT_COLOR='#595078'
SCALE=3


@lru_cache(maxsize=12)
def font(size=14,scale=1):
    for name in ('C:/Windows/Fonts/msyh.ttc','C:/Windows/Fonts/msyhbd.ttc','DejaVuSans.ttf'):
        try:return ImageFont.truetype(name,size*scale)
        except OSError:pass
    return ImageFont.load_default(size=size*scale)


@dataclass(frozen=True)
class BubbleLayout:
    lines:tuple[str,...]
    width:int
    height:int
    font_size:int
    line_height:int
    truncated:bool=False


@lru_cache(maxsize=48)
def layout_text(text,max_width=300,max_height=420):
    if not isinstance(text,str):raise ValueError('Bubble text must be a string')
    max_width=max(96,min(360,int(max_width)));max_height=max(82,min(800,int(max_height)))
    text=text.replace('\r\n','\n').replace('\r','\n').replace('\t','    ')[:1024]
    size=14 if max_width>=180 else 12;f=font(size);line_height=22 if size==14 else 19
    content_width=max_width-64;lines=[]
    for paragraph in text.split('\n'):
        line=''
        for char in paragraph:
            if line and f.getlength(line+char)>content_width:
                lines.append(line.rstrip());line=char.lstrip()
            else:line+=char
        lines.append(line.rstrip())
    max_lines=max(1,(max_height-64)//line_height)
    truncated=len(lines)>max_lines
    if truncated:
        lines=lines[:max_lines];last=lines[-1]
        while last and f.getlength(last+'…')>content_width:last=last[:-1]
        lines[-1]=last+'…'
    longest=max((f.getlength(line)for line in lines),default=0)
    width=min(max_width,max(min(208,max_width),math.ceil(longest)+64))
    height=max(86,len(lines)*line_height+64)
    return BubbleLayout(tuple(lines),width,height,size,line_height,truncated)


def place_bubble(layout,pet_rect,workarea):
    """Prefer above the head, otherwise a free side; clamp to the work area."""
    x,y,width,height=workarea;l,t,r,b=pet_rect;w,h=layout.width,layout.height
    anchor=(l+r)/2
    def clamp(value,low,high):return round(max(low,min(max(low,high),value)))
    def horizontal(above):
        bx=clamp(anchor-w+38,x+4,x+width-w-4)
        by=round(t-h-8 if above else b+8)
        side='left'if anchor<bx+w/2 else'right'
        return bx,by,('bottom-'if above else'top-')+side
    if t-h-8>=y+4:return horizontal(True)
    by=clamp(t-18,y+4,y+height-h-4)
    if l-w-10>=x+4:return round(l-w-10),by,'right'
    if r+w+10<=x+width-4:return round(r+10),by,'left'
    if b+h+8<=y+height-4:return horizontal(False)
    bx=clamp(anchor-w+38,x+4,x+width-w-4)
    by=clamp(t-h-8,y+4,y+height-h-4)
    return bx,by,'bottom-left'if anchor<bx+w/2 else'bottom-right'


@lru_cache(maxsize=48)
def render_bubble(layout,tail='bottom-right'):
    if tail not in ('bottom-right','bottom-left','top-right','top-left','left','right'):
        raise ValueError('Unknown bubble tail')
    s=SCALE;w,h=layout.width,layout.height;size=(w*s,h*s)
    l,t,r,b=14,14,w-14,h-25;cut=12
    def points(vertices):return [(round(x*s),round(y*s))for x,y in vertices]
    shell=[(l+cut,t),(r-cut,t),(r,t+cut),(r,b-cut),(r-cut,b),(l+cut,b),(l,b-cut),(l,t+cut)]
    mask=Image.new('L',size);md=ImageDraw.Draw(mask);md.polygon(points(shell),fill=255)
    if tail=='bottom-right':triangle=[(r-58,b-2),(r-26,b+14),(r-31,b-2)]
    elif tail=='bottom-left':triangle=[(l+58,b-2),(l+26,b+14),(l+31,b-2)]
    elif tail=='top-right':triangle=[(r-58,t+2),(r-26,t-10),(r-31,t+2)]
    elif tail=='top-left':triangle=[(l+58,t+2),(l+26,t-10),(l+31,t+2)]
    elif tail=='right':triangle=[(r-2,t+23),(r+10,t+38),(r-2,t+44)]
    else:triangle=[(l+2,t+23),(l-10,t+38),(l+2,t+44)]
    md.polygon(points(triangle),fill=255)
    # Soft violet shadow, never black. The alpha backend keeps this translucent.
    image=Image.new('RGBA',size)
    shadow=Image.new('RGBA',size,(137,117,187,0));shadow.putalpha(mask.filter(ImageFilter.GaussianBlur(3*s)).point(lambda a:round(a*.20)))
    image.alpha_composite(shadow,(0,3*s))
    fill=Image.new('RGBA',size);d=ImageDraw.Draw(fill)
    for row in range(h*s):
        v=max(0,min(1,(row/s-t)/max(1,b-t)))
        rgb=tuple(round(a+(z-a)*v)for a,z in zip((250,247,255),(234,224,250)))
        d.line((0,row,w*s,row),fill=rgb+(250,))
    fill.putalpha(mask.point(lambda a:round(a*250/255)));image.alpha_composite(fill)
    facets=Image.new('RGBA',size);fd=ImageDraw.Draw(facets)
    for vertices,color in [
        ([(l+cut,t+2),(r-cut,t+2),(r-34,t+13),(l+32,t+10)],(255,255,255,166)),
        ([(l+2,t+cut),(l+cut+3,t+3),(l+20,t+27),(l+3,b-cut)],(255,255,255,177)),
        ([(r-2,t+cut),(r-17,t+28),(r-3,b-cut),(r-cut,b-3)],(189,176,231,73)),
        ([(l+cut,b-3),(l+32,b-12),(r-30,b-9),(r-cut,b-3)],(202,188,234,90)),
        ([(r-cut,t+3),(r-34,t+13),(r-16,t+26)],(213,204,242,114))]:
        fd.polygon(points(vertices),fill=color)
    facets.putalpha(ImageChops.multiply(facets.getchannel('A'),mask));image.alpha_composite(facets)
    inner=mask.filter(ImageFilter.MinFilter(7));ring=ImageChops.subtract(mask,inner)
    line=Image.new('RGBA',size,(215,192,143,255));line.putalpha(ring);image.alpha_composite(line)
    inner2=mask.filter(ImageFilter.MinFilter(13));fine=ImageChops.subtract(inner,inner2)
    line=Image.new('RGBA',size,(189,174,226,255));line.putalpha(fine);image.alpha_composite(line)
    # Small faceted lilac-blue jewel; its frame uses the same champagne as the rim.
    d=ImageDraw.Draw(image);cx,cy=l+6,t+7
    d.polygon(points([(cx,cy-12),(cx+9,cy),(cx,cy+12),(cx-9,cy)]),fill='#FDF8FF',outline='#D3BC8A',width=s)
    d.polygon(points([(cx,cy-9),(cx+6,cy),(cx,cy+9),(cx-6,cy)]),fill='#B1AFE9',outline='#8E8CC7',width=max(1,s//2))
    d.polygon(points([(cx,cy-8),(cx-5,cy),(cx,cy+2)]),fill='#E1E2FF')
    d.line(points([(cx,cy-8),(cx,cy+8)]),fill='#D2D6FF',width=1*s)
    # B's crystalline corner accent, now pearl/lilac instead of icy cyan.
    sx,sy=r-16,t+7
    for angle in (0,math.pi/3,2*math.pi/3):
        dx,dy=math.cos(angle)*7,math.sin(angle)*7
        p=points([(sx-dx,sy-dy),(sx+dx,sy+dy)])
        d.line(p,fill='#C9BDE7',width=3*s);d.line(p,fill='#FFFFFF',width=s)
    d.ellipse((round((r-33)*s),round((t+5)*s),round((r-30)*s),round((t+8)*s)),fill='#E2CEA3')
    f=font(layout.font_size,s);text_top=(t+b)/2-(len(layout.lines)-1)*layout.line_height/2
    for index,line in enumerate(layout.lines):
        yy=(text_top+index*layout.line_height)*s
        if len(layout.lines)==1:d.text((w*s/2,yy),line,font=f,fill=TEXT_COLOR,anchor='mm')
        else:d.text((32*s,yy),line,font=f,fill=TEXT_COLOR,anchor='lm')
    return image.resize((w,h),Image.Resampling.LANCZOS)


class CrystalBubble:
    def __init__(self,root):
        self.win=tk.Toplevel(root);self.win.withdraw();self.win.overrideredirect(True);self.win.attributes('-topmost',True)
        self.key='#010203';self.win.configure(bg=self.key)
        self.canvas=tk.Canvas(self.win,bg=self.key,highlightthickness=0);self.canvas.pack()
        self.item=self.canvas.create_image(0,0,anchor='nw')
        self.surface=None;self.image=None;self.signature=None;self.fallback=False;self.error=''
        self.text='';self.placement=None
        self.win.bind('<Destroy>',self._destroy,add='+')

    def _destroy(self,event):
        if event.widget==self.win and self.surface:self.surface.close();self.surface=None

    def hide(self):self.win.withdraw()

    def show(self,text,pet_rect,workarea):
        self.text=text
        layout=layout_text(text,min(300,workarea[2]-16),min(420,workarea[3]-16))
        bx,by,tail=place_bubble(layout,pet_rect,workarea)
        signature=(layout,tail);changed=signature!=self.signature
        if changed:
            self.image=render_bubble(layout,tail);self.signature=signature
            self.canvas.configure(width=layout.width,height=layout.height)
            if self.surface and self.surface.size!=self.image.size:self.surface.close();self.surface=None
        self.placement=(bx,by,layout.width,layout.height,tail)
        self.win.geometry('%dx%d%+d%+d'%(layout.width,layout.height,bx,by));self.win.deiconify();self.win.update_idletasks()
        if not self.surface and not self.fallback:
            try:self.surface=WindowsAlphaSurface(self.win,self.image.size)
            except OSError as error:self._fallback(error)
        if self.surface:
            try:self.surface.present(self.image,bx,by)
            except OSError as error:self._fallback(error)
        if self.fallback and (changed or not hasattr(self,'photo')):
            self.photo=ImageTk.PhotoImage(opaque_cutout(self.image),master=self.win);self.canvas.itemconfigure(self.item,image=self.photo)

    def _fallback(self,error):
        self.error=str(error);self.fallback=True
        logging.getLogger(__name__).warning('Bubble per-pixel alpha unavailable: %s',error)
        if self.surface:self.surface.close();self.surface=None
        try:self.win.attributes('-transparentcolor',self.key)
        except tk.TclError:pass
