"""Shared visual selection for Tk and browser. The physics never waits for a clip."""
import math


def _frame(group,index):
    return 'feedback-v3-%s-%d.png'%(group,index)


def _sequence(age,frames,durations):
    elapsed=0.
    for frame,duration in zip(frames,durations):
        elapsed+=duration
        if age<elapsed:return frame
    return frames[-1]


def presentation(s):
    mode=s['state'];age=s['age'];asset=None;phase='';roll=0.
    if mode=='drag':
        phase='held';speed=abs(s['dragVx'])+abs(s['dragVy'])
        if age<.12:index=0
        elif s['lean']<-1.1:index=(2,3)[int(age/.17)%2]
        elif s['lean']>1.1:index=(5,6)[int(age/.17)%2]
        elif speed>.035 or age<.6:index=(1,4,1,7)[int(age/.18)%4]
        else:index=7
        asset=_frame('held',index);roll=s['lean']*.25
    elif mode=='fall':
        phase=s['airPhase']
        if phase=='rise':index=(0,1,2,1)[int(s['phaseAge']/.14)%4]
        elif phase=='apex':index=3 if s['phaseAge']<.055 else 4
        elif s['y']<.065:index=7
        else:index=(5,6,5,7)[int(s['phaseAge']/.13)%4]
        asset=_frame('air',index);roll=max(-4,min(4,-s['vx']*8))
    elif mode=='landing':
        phase='soft_land'if s['landingKind']=='soft'else'land'
        if s['landingKind']=='soft':
            index=_sequence(age,[0,2,4],[.055,.09,.135])
        else:index=_sequence(age,[0,1,2,3,4],[.07,.15,.15,.16,.27])
        asset=_frame('landing',index)
    elif mode=='dizzy':
        phase='hard_land'
        index=_sequence(age,[5,6,7,3,4],[.12,.70,.30,.16,.22])
        asset=_frame('landing',index)
        if .12<age<.82:roll=math.sin((age-.12)*8)*1.1
    return {'asset':asset,'phase':phase,'roll':roll}
