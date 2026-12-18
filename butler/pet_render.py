"""Fixed cutout layers + frame clips, rendered identically from controller snapshots."""
from pathlib import Path
import json,math
from PIL import Image
ASSETS=Path(__file__).resolve().parent.parent/'pet/assets'


class PetRenderer:
    def __init__(self, size=(240,360)):
        self.size=size
        self.manifest=json.loads((ASSETS/'manifest.json').read_text(encoding='utf8'))
        self.scale=size[0]/self.manifest['width']
        names={p['file']for p in self.manifest['layers']}
        names|={f for a in self.manifest['animations'].values()for f in a['frames']}
        names|={f for a in self.manifest.get('feedback',{}).values()for f in a['frames']}
        self.images={n:Image.open(ASSETS/n).convert('RGBA').resize(size,Image.Resampling.LANCZOS)for n in names}
        self.layers={p['name']:p for p in self.manifest['layers']}
        self.animation_cache={}

    def asset(self,state):
        if state.get('camera',{}).get('asset'):return state['camera']['asset']
        if state.get('feedback',{}).get('asset'):
            return state['feedback']['asset']
        name='walk'if state['state']=='run'else state['state']
        a=self.manifest['animations'].get(name)
        if not a:return None
        age=state['age']*(1.8 if state['state']=='run'else 1)*1000
        total=sum(a['durations'])
        age=min(age,total-1)if name=='jump'else age%total
        acc=0
        for i,duration in enumerate(a['durations']):
            acc+=duration
            if age<acc:return a['frames'][i]
        return a['frames'][-1]

    def render(self,state):
        key=self.asset(state)
        if key:
            result=self.images[key].copy()
        else:
            result=Image.new('RGBA',self.size)
            for pose in state['pose']:
                layer=self.layers[pose['name']];im=self.images[layer['file']]
                pivot=tuple(v*self.scale for v in layer['pivot'])
                # Pillow's positive angle is counter-clockwise; JS canvas uses clockwise.
                if pose['angle']:
                    im=im.rotate(-pose['angle'],Image.Resampling.BICUBIC,center=pivot)
                if abs(pose['sy']-1)>.0001:
                    im=im.transform(self.size,Image.Transform.AFFINE,(1,0,0,0,1/pose['sy'],pivot[1]*(1-1/pose['sy'])),Image.Resampling.BICUBIC)
                result.alpha_composite(im,(0,round(pose['dy']*self.scale)))
        power=state.get('camera',{}).get('jumpPower')
        if power is not None and key and state['state']=='jump':
            floor=self.images[key].getbbox()[3];offset=round((1-power)*max(0,680*self.scale-floor))
            if offset:
                shifted=Image.new('RGBA',self.size);shifted.alpha_composite(result,(0,offset));result=shifted
        if state['state'] in ('walk','run') and state['facing']<0:
            result=result.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        roll=state.get('feedback',{}).get('roll',0)
        if roll:
            result=result.rotate(-roll,Image.Resampling.BICUBIC,center=(self.size[0]/2,420*self.scale))
        return result
