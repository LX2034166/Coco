"""Small continuous illustration deformations, with a pinned outline and feet.

This is a raster mesh, not a skeletal rig. Facial anchors belong to idle.png.
"""
import math
from PIL import Image,ImageDraw,ImageFilter


def smooth(value):
    value=max(0.,min(1.,value))
    return value*value*(3-2*value)


class Presence:
    def __init__(self,relaxed=None):
        self.time=None;self.gaze=0.;self.listen=0.;self.speak=0.
        self.relaxed=relaxed;self.masks={}
        for name,box in [('eyes',(280,98,378,142)),('mouth',(315,134,357,166))]:
            mask=Image.new('L',(640,960));draw=ImageDraw.Draw(mask)
            if name=='eyes':
                draw.ellipse((281,113,330,141),fill=255);draw.ellipse((328,98,376,129),fill=255)
            else:draw.ellipse(box,fill=255)
            self.masks[name]=mask.filter(ImageFilter.GaussianBlur(2))

    def deform(self,image,state):
        now=state['time'];dt=min(.1,max(0.,now-self.time)) if self.time is not None else .04
        self.time=now
        activity=state.get('presence','idle')
        weight=1-math.exp(-dt*9)
        self.gaze+=(state.get('stageLook',0)-self.gaze)*weight
        self.listen+=((activity=='listening')-self.listen)*weight
        self.speak+=((activity=='speaking')-self.speak)*weight
        breath=math.sin(now*1.65)
        reduced=state.get('reducedMotion',False)
        # A brief close/open every few seconds; sleep is handled by its own pose.
        phase=now%4.7
        blink=math.sin(math.pi*(phase-3.9)/.21)**2 if 3.9<phase<4.11 else 0.
        mode=state['state'];age=state['age']
        reaction=math.sin(math.pi*min(1,age/(.65 if mode=='poke'else 1.3))) if mode in ('poke','pet') else 0.
        mouth=self.speak*(.35+.65*(.5+.5*math.sin(now*17)))
        if mode=='poke':mouth=max(mouth,reaction)
        if mode=='pet':blink=max(blink,reaction)
        image=image.copy()
        if self.relaxed is not None:
            image.paste(self.relaxed,(0,0),self.masks['mouth'].point(lambda a:round(a*(1-mouth))))
            if blink>0:image.paste(self.relaxed,(0,0),self.masks['eyes'].point(lambda a:round(a*blink)))
        if mode=='pet'and reaction>0:
            blush=Image.new('RGBA',image.size);draw=ImageDraw.Draw(blush)
            for box in ((291,137,310,146),(354,124,371,133)):
                draw.ellipse(box,fill=(235,121,157,round(62*reaction)))
            image=Image.alpha_composite(image,blush.filter(ImageFilter.GaussianBlur(2)))
        if reduced:return image
        xs=[0,128,192,240,272,304,336,368,400,448,512,640]
        ys=[0,32,64,96,128,160,184,208,240,320,448,640,740,768,960]
        def source(x,y):
            if y>=740:return x,y
            sx,sy=float(x),float(y)
            upper=max(0.,1-y/740)
            edge=math.sin(math.pi*x/640)**2
            head=math.exp(-((y-150)/115)**2)
            if mode in ('pet','poke')and y<208:
                # A small head bow/tilt, with neck and torso pinned. No body squash.
                envelope=reaction*(1-smooth((y-174)/34))*smooth((x-205)/65)*(1-smooth((x-390)/65))
                tilt=(-4.5 if mode=='pet'else 4.0*math.cos(age*8))*envelope
                angle=math.radians(tilt);dx,dy=x-330,y-205
                sx+=(dx*math.cos(angle)-dy*math.sin(angle)-dx)
                sy+=(dx*math.sin(angle)+dy*math.cos(angle)-dy)-(5 if mode=='pet'else -3)*envelope
            sx-=(self.gaze*3.8+self.listen*1.4)*head*edge
            # Outer hair moves more slowly than the torso, without moving the feet.
            hair=max(0.,abs(x-320)/300-.22)
            sx-=math.sin(now*1.25-y*.006)*1.7*hair*upper
            sy+=(breath*1.4+self.listen*1.1)*upper*edge
            sy+=self.listen*head*(x-320)*.012
            # Touch reactions belong to the face and contact feedback, not body squash.
            return sx,sy
        vertices={(x,y):source(x,y) for y in ys for x in xs}
        mesh=[]
        for y0,y1 in zip(ys,ys[1:]):
            for x0,x1 in zip(xs,xs[1:]):
                # Destination boxes need integer boundaries, source quads may be fractional.
                quad=sum((vertices[x,y] for x,y in ((x0,y0),(x0,y1),(x1,y1),(x1,y0))),())
                box=(round(x0),round(y0),round(x1),round(y1))
                if box[2]>box[0] and box[3]>box[1]:mesh.append((box,quad))
        result=image.transform(image.size,Image.Transform.MESH,mesh,Image.Resampling.BILINEAR)
        result.paste(image.crop((0,768,640,960)),(0,768))
        return result
