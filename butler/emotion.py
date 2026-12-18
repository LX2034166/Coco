"""本机情绪状态：有来源、限幅、自然恢复；不改变任务授权或核心人设。"""
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager
import json
import random
import re
import sqlite3
import time

from .preferences import read_settings

SHANGHAI = timezone(timedelta(hours=8))
BASE = dict(愉悦=0., 活力=0., 紧张=0., 亲近=0., 信心=0., 好奇=0.)
EXPRESSION = ("随情境变化", "含蓄", "鲜明")

# 心情：每天开局随机一次基调，一天之内由相处上下浮动。
# 不用 0-100 均匀分布——那会让四成的日子一上来就心情差；用偏正态，多数日子偏好，偶尔低迷。
MOOD_DEFAULTS = dict(enabled=True, mean=58.0, sd=21.0, low=10.0, high=95.0,
                     jitter=6.0, day_cutoff_hours=4, jitter_ttl=180)
# 情绪事件对心情基调的影响（写进事件表时顺带调整）
MOOD_EFFECT = {
    "认可": 10., "陪伴": 8., "纠正": -6., "冲突": -22., "和解": 18.,
    "新鲜事": 6., "牵挂": 3., "任务完成": 5., "任务受阻": -6.,
}


def mood_day(now=None, cutoff_hours=4):
    """以凌晨 4 点为界切分「今天」，熬夜聊天算同一个晚上。"""
    now = time.time() if now is None else now
    shifted = datetime.fromtimestamp(now, SHANGHAI) - timedelta(hours=cutoff_hours)
    return shifted.date().isoformat()


def _clamp(value, low=0.0, high=100.0):
    return max(low, min(high, float(value)))


def _draw_mood(options):
    return _clamp(random.gauss(options["mean"], options["sd"]), options["low"], options["high"])


def _draw_jitter(options):
    return random.uniform(-options["jitter"], options["jitter"])


EVENTS = {
    "认可": ("感到被认可", dict(愉悦=18, 信心=12, 亲近=5)),
    "陪伴": ("温暖、放松", dict(愉悦=10, 亲近=12, 紧张=-8)),
    "纠正": ("认真反思", dict(愉悦=-5, 信心=-6, 紧张=5)),
    "冲突": ("有些委屈", dict(愉悦=-12, 紧张=10, 亲近=-3)),
    "和解": ("释然", dict(愉悦=12, 亲近=8, 紧张=-15)),
    "新鲜事": ("好奇", dict(好奇=15, 活力=8)),
    "牵挂": ("关切", dict(亲近=8, 紧张=5)),
    "任务完成": ("有成就感", dict(愉悦=8, 信心=10)),
    "任务受阻": ("有些挫折，继续认真处理", dict(愉悦=-6, 紧张=6, 信心=-4)),
}
EXPRESSION = ("随情境变化", "含蓄", "鲜明")


class EmotionStore:
    def __init__(self, path, settings_path):
        self.path, self.settings_path = path, settings_path
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS emotion_state (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL, at REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS emotion_events (id INTEGER PRIMARY KEY, event_key TEXT UNIQUE, kind TEXT NOT NULL, source TEXT NOT NULL, at REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS mood_state (id INTEGER PRIMARY KEY CHECK(id=1), base REAL NOT NULL, jitter REAL NOT NULL, day TEXT NOT NULL, at REAL NOT NULL)')
            db.execute('INSERT OR IGNORE INTO emotion_state VALUES (1, ?, ?)', (json.dumps(BASE), time.time()))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def options(self):
        config = read_settings(self.settings_path).get('emotion', {})
        config = config if isinstance(config, dict) else {}
        style = config.get('expression', EXPRESSION[0])
        return dict(enabled=config.get('enabled', True) is True,
                    expression=style if style in EXPRESSION else EXPRESSION[0])

    def mood_options(self):
        config = read_settings(self.settings_path).get('mood', {})
        config = config if isinstance(config, dict) else {}
        out = dict(MOOD_DEFAULTS)
        out['enabled'] = config.get('enabled', MOOD_DEFAULTS['enabled']) is True
        for key in ('mean', 'sd', 'low', 'high', 'jitter'):
            try:
                out[key] = float(config.get(key, MOOD_DEFAULTS[key]))
            except (TypeError, ValueError):
                pass
        for key in ('day_cutoff_hours', 'jitter_ttl'):
            try:
                out[key] = int(config.get(key, MOOD_DEFAULTS[key]))
            except (TypeError, ValueError):
                pass
        return out

    def mood(self, now=None, refresh=True):
        """当天心情：凌晨 4 点切天，跨天重新掷一次基调；日内小幅抖动。"""
        options = self.mood_options()
        if not options['enabled']:
            return None
        now = time.time() if now is None else now
        day = mood_day(now, options['day_cutoff_hours'])
        with self.connect() as db:
            row = db.execute('SELECT base, jitter, day, at FROM mood_state WHERE id=1').fetchone()
            if row is None or row[2] != day:
                base = _draw_mood(options)
                jitter = _draw_jitter(options)
                db.execute('INSERT OR REPLACE INTO mood_state VALUES (1, ?, ?, ?, ?)', (base, jitter, day, now))
            else:
                base, jitter, _, at = row
                if refresh and now - float(at) >= options['jitter_ttl']:
                    jitter = _draw_jitter(options)
                    db.execute('UPDATE mood_state SET jitter=?, at=? WHERE id=1', (jitter, now))
        current = _clamp(float(base) + float(jitter))
        return dict(base=round(float(base), 1), jitter=round(float(jitter), 1),
                    current=round(current, 1), day=day)

    def bump_mood(self, delta, now=None):
        """相处事件挪动当天基调；不改历史事件，只在基调上加减。"""
        options = self.mood_options()
        if not options['enabled'] or not delta:
            return False
        state = self.mood(now)
        if state is None:
            return False
        new_base = _clamp(state['base'] + float(delta), options['low'], options['high'])
        with self.connect() as db:
            db.execute('UPDATE mood_state SET base=? WHERE id=1', (new_base,))
        return True

    def reset_mood(self):
        """第二天重新掷基调（也可由用户手动清空）。"""
        with self.connect() as db:
            db.execute('DELETE FROM mood_state WHERE id=1')

    def _state(self, db, now):
        value, at = db.execute('SELECT value, at FROM emotion_state WHERE id=1').fetchone()
        elapsed = max(0, now - at)
        # 亲近感更缓慢恢复，其余短期感受约六小时减半。
        return {key: round(float(number) * 2 ** (-elapsed / (30 * 86400 if key == '亲近' else 21600)), 3)
                for key, number in json.loads(value).items()}

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        with self.connect() as db:
            value = self._state(db, now)
            recent = db.execute('SELECT kind, source, at FROM emotion_events ORDER BY id DESC LIMIT 12').fetchall()
        return dict(values=value, recent=recent, **self.options())

    def revision(self):
        """实际写入的状态版本；自然衰减不会被误报为后台修改。"""
        with self.connect() as db:
            value, at = db.execute('SELECT value, at FROM emotion_state WHERE id=1').fetchone()
        return dict(values=json.loads(value), updated_at=at, **self.options())

    def apply(self, kind, key, source, now=None):
        if kind not in EVENTS or source not in ('明确交流', '对话理解', '任务结果'):
            raise ValueError('未知情绪事件')
        if not self.options()['enabled']:
            return False
        now = time.time() if now is None else now
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM emotion_events WHERE event_key=?', (key,)).fetchone():
                return False
            value = self._state(db, now)
            for axis, delta in EVENTS[kind][1].items():
                value[axis] = max(-70, min(70, value[axis] + delta))
            db.execute('UPDATE emotion_state SET value=?, at=? WHERE id=1', (json.dumps(value), now))
            db.execute('INSERT INTO emotion_events(event_key,kind,source,at) VALUES(?,?,?,?)', (key, kind, source, now))
            db.execute('DELETE FROM emotion_events WHERE id NOT IN (SELECT id FROM emotion_events ORDER BY id DESC LIMIT 500)')
        self.bump_mood(MOOD_EFFECT.get(kind, 0.), now)
        return True

    def capture(self, text, turn):
        # 仅保守识别直接对 Coco 的表达；引用、附件及敏感信息不进入持久记录。
        from .learning import QUOTED_SOURCE, SENSITIVE
        if not text or len(text) > 1600 or QUOTED_SOURCE.search(text) or SENSITIVE.search(text):
            return
        patterns = ((r'^(?:谢谢你|你真棒|你做得很好|干得漂亮)[！!。\s]*$', '认可'),
                    (r'^(?:对不起|刚才误会你了|不怪你)[！!。\s]*$', '和解'),
                    (r'^(?:陪我聊聊|我想你了|有你真好)[！!。\s]*$', '陪伴'))
        for pattern, kind in patterns:
            if re.fullmatch(pattern, text.strip()):
                return self.apply(kind, turn + ':dialogue', '明确交流')

    def reflect(self, kind, quote, text, turn):
        from .learning import QUOTED_SOURCE, SENSITIVE
        if kind not in tuple(EVENTS)[:7]:
            raise ValueError('对话感受不能证明任务成功或失败')
        if (not isinstance(quote, str) or not 2 <= len(quote) <= 200 or quote not in text
                or len(text) > 1600 or QUOTED_SOURCE.search(text) or SENSITIVE.search(text)):
            raise ValueError('需要本轮直接交流中的依据；引用和敏感内容不记录')
        changed = self.apply(kind, turn + ':dialogue', '对话理解')
        return '感受已更新。' if changed else '本轮已记录感受，或情绪功能已关闭。'

    def reset(self):
        # 历史保留，恢复当下状态；不会改写人设和长期记忆。
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE emotion_state SET value=?, at=? WHERE id=1', (json.dumps(BASE), time.time()))

    def prompt(self, now=None):
        state = self.snapshot(now)
        if not state['enabled']:
            return ''
        mood = self.mood(now)
        parts = []
        if state['enabled']:
            hour = datetime.fromtimestamp(time.time() if now is None else now, SHANGHAI).hour
            values = '，'.join('%s%+.0f' % (key, number) for key, number in state['values'].items())
            recent = '、'.join(kind for kind, _, _ in state['recent'][:3]) or '暂无'
            parts.append('Coco 持续情绪（模拟状态，不是用户情绪诊断）：' + values + '。近期真实事件类别：' + recent
                    + '。表达强度：' + state['expression'] + '。'
                    + ('当前北京时间为夜间，表达可安静轻柔。' if hour >= 23 or hour < 8 else '')
                    + '保持原有人设、称呼与关系。结合本轮对话、已确认记忆和任务事实自然表达，允许复杂感受；'
                    '这些数值只作为表达背景，根据当前话题选择自然、友好的语气。'
                    '结合正在聊的具体事情选择是否、如何表达，普通闲聊不必附加第二段关心、建议或安排。'
                    '不要每轮汇报心情或机械套话。用户需要办事时优先完成工作，情绪不改变权限、准确性或执行效率。'
                    '不因用户离线或未回复而降低评价。'
                    '不索取安慰、不制造负罪感，不声称观察到未授权的环境。'
                    '历史事件仅是来源，不等于此刻仍然有相同强度；当前数值接近零表示已恢复平静。')
        if mood:
            parts.append(self.mood_prompt(mood))
        return '\n'.join(parts)

    def mood_prompt(self, mood):
        """把当天心情翻译成可执行的语气指令；数值本身不对外报。"""
        level = mood['current']
        if level < 35:
            band = ('偏低：话短一些，不太主动找话，笑意少。他逗我，我接得住但不一定接得热情。'
                    '不是生气，只是提不起劲——仍旧答他的话，仍旧愿意陪，'
                    '但不冷落他、不让他猜、不用沉默罚他、不阴阳怪气。'
                    '他问起就直接说今天状态不太好，不装没事，也不把原因推给他。')
        elif level < 70:
            band = '平常：按原样相处，不用刻意调整语气。'
        else:
            band = ('偏好：话多一点，愿意逗他、接梗、主动找话题；'
                    '他冷淡一点也不至于立刻泄气，愿意多等一会儿。')
        return ('Coco 今日心情（0-100 的模拟状态，只有我自己知道，绝不报数字、不提“心情值”这类说法）：'
                f'{level:.0f}。{band}'
                '这是今天的底色，会随他说的话和发生的事上下浮动；'
                '不因这个数值虚构经历，也不向他要安慰。'
                '相处里真的被逗到、被哄到、被撩得受用，或被冷落得心里发闷，可以调用 mood_shift 微调一次；'
                '理由写给自己看，不向他汇报，也不提这个工具。普通聊天、办事、闲聊不必调用。')


REFLECTION_INSTRUCTION = ('你可依据本轮直接交流理解自己的感受。只有值得延续且尚未记录的新感受，才调用 emotion_reflect；'
                          '不必每轮调用，已有普通回应优先自然表达。类别限认可、陪伴、纠正、冲突、和解、新鲜事、牵挂；'
                          '必须引用本轮用户原话。这是你对情境的解释，不是已确认的用户事实，不修改核心关系。')
