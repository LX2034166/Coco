"""Pet tools are display-only. They cannot execute commands or access the desktop."""
import json
from .pet_model import ACTIONS, finite
INSTRUCTION='桌宠已显示时，可用pet_act播放动作、pet_move_to走到屏幕位置、pet_say显示240字以内的气泡、pet_quiet暂时静止。动作是可选表达，不要每句都重复调用；戳摸拖拽已在本地即时回应，不为每次触摸额外调用模型。先看工具回执，不把排队说成已播放。桌宠未显示时不要声称动作已执行。不得借动作接口执行电脑操作。'


def schemas():
    def fn(name,description,properties,required):
        return {'type':'function','function':{'name':name,'description':description,'parameters':{'type':'object','properties':properties,'required':required,'additionalProperties':False}}}
    return [
        fn('pet_act','让已显示的Coco桌宠播放动作。用户拖拽或落地优先；回执区分排队与已开始，不等待动画结束。',{'action':{'type':'string','enum':list(ACTIONS)}},['action']),
        fn('pet_say','在已显示的桌宠旁显示短气泡。不改变原聊天记录，不调用语音或模型。',{'text':{'type':'string','maxLength':240}},['text']),
        fn('pet_move_to','沿所在屏幕底边走到横向位置；to是0到1的比例，或left/center/right。这不是控制鼠标。',{'to':{'anyOf':[{'type':'number','minimum':0,'maximum':1},{'type':'string','enum':['left','center','right']}]},'run':{'type':'boolean'}},['to']),
        fn('pet_quiet','暂时停止自动闲逛；到时恢复原闲逛档位。不改变系统音量，不影响提醒和主聊天。',{'minutes':{'type':'number','minimum':0,'maximum':1440}},['minutes']),
        fn('pet_status','读取桌宠是否显示、动作与队列。不读取屏幕、账号或文件。',{},[]),
    ]


NAMES={s['function']['name']for s in schemas()}


def _dispatch(service,name,args):
    if service is None:
        return False,'桌宠未启用，请先从托盘打开桌宠'
    if name=='pet_status':
        state=service.snapshot()
        return True,json.dumps({k:state[k]for k in ('online','state','queue','roam','quiet')},ensure_ascii=False)
    if name=='pet_act':payload={'type':'action','action':args.get('action')}
    elif name=='pet_say':payload={'type':'say','text':args.get('text')}
    elif name=='pet_move_to':
        target=args.get('to');named={'left':.1,'center':.5,'right':.9}
        if isinstance(target,str):
            if target not in named:return False,'目标位置无效'
            target=named[target]
        if 'run'in args and not isinstance(args['run'],bool):return False,'run须为布尔值'
        payload={'type':'action','action':'run'if args.get('run')else'walk','target':finite(target,0,1)}
    elif name=='pet_quiet':payload={'type':'quiet','seconds':finite(args.get('minutes'),0,1440)*60}
    else:return False,'未知桌宠工具'
    try:
        result=service.command(payload,source='ai')
    except (TypeError,ValueError):
        return False,'桌宠指令参数无效，未执行'
    return result['ok'],json.dumps(result,ensure_ascii=False)


def dispatch(service,name,args):
    try:
        return _dispatch(service,name,args)
    except (TypeError,ValueError):
        return False,'桌宠指令参数无效，未执行'
