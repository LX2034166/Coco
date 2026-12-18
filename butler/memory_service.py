"""对话和子任务的统一记忆入口；复用现有存储，不复制个人库。"""
from datetime import datetime
import hashlib
import json
import re

from .preferences import read_settings
from .temporal_memory import SHANGHAI
from .knowledge import ranked_notes
from .rag import POLICY, day_value
from .learning import SENSITIVE


def fingerprint(item):
    keys = ("id", "body", "title", "category", "entity", "tags", "status", "source", "quote", "valid_from", "valid_until", "event_at", "kind", "updated_at", "digest")
    return hashlib.sha256(json.dumps({k: item.get(k) for k in keys}, sort_keys=True,
                                   ensure_ascii=False).encode()).hexdigest()


class MemoryService:
    def __init__(self, knowledge, settings_path=None, daily=None):
        self.knowledge, self.settings_path, self.daily = knowledge, settings_path, daily

    def open(self, request="", session_id="", turn_id="", *, enabled=True, can_write=False, current=None):
        return MemoryAccess(self, request, session_id, turn_id, enabled, can_write, current)

    def get(self, key):
        key = str(key or "")
        rag = self.knowledge.rag
        if rag is not None:
            return dict(rag.get(key if key.startswith(("mem:", "legacy:", "chat:")) else "legacy:" + key))
        note_id = key.removeprefix("legacy:")
        with self.knowledge.connect() as db:
            row = db.execute("SELECT * FROM memory_notes WHERE id=?", (note_id,)).fetchone()
        if row is None:
            raise ValueError("记忆不存在或不可用")
        item = dict(row)
        item.update(id="legacy:" + note_id, status="archived" if item["archived"] else "active",
                    source="legacy", quote="", kind="事实", valid_from="", valid_until="", event_at="")
        return item


class MemoryAccess:
    def __init__(self, service, request, session_id, turn_id, enabled, can_write, current, *, grants=None):
        self.service, self.request = service, str(request)
        self.session_id, self.turn_id = str(session_id), str(turn_id)
        self.enabled, self.can_write, self.current = enabled, can_write, current
        self.grants = grants  # None为主任务；子任务仅允许固定ID及其版本。
        self.seen = {}

    def _check(self):
        if self.current is not None and not self.current():
            raise ValueError("记忆访问所属任务已结束或被中断")
        rag = self.service.knowledge.rag
        options = rag.options() if rag is not None else read_settings(self.service.settings_path).get("personal_memory", {}) if self.service.settings_path else {}
        if not self.enabled or options.get("enabled", True) is not True:
            raise ValueError("本轮个人记忆调用已关闭")
        return options

    def _item(self, key, *, history=False, as_of=""):
        options = self._check()
        item = self.service.get(key)
        identity = item["id"]
        if self.grants is not None:
            if history or as_of or identity not in self.grants or self.grants[identity] != fingerprint(item):
                raise ValueError("子任务未获准读取该记忆，或记忆已变化，请交由主Coco重新核对")
        if (history or as_of or item["status"] in ("episode", "superseded")) and options.get("history", True) is not True:
            raise ValueError("历史记忆调用已关闭")
        today = datetime.now(SHANGHAI).date().isoformat()
        when = day_value(as_of) or today
        date_valid = ((not item.get("valid_from") or item["valid_from"] <= when)
                      and (not item.get("valid_until") or item["valid_until"] >= when))
        allowed = ("active", "episode", "superseded") if history or as_of else ("active", "episode")
        if item["status"] not in allowed or ((not history or as_of) and not date_valid):
            raise ValueError("记忆未确认、已停用或不在查询日期有效期内；回查过去请明确使用history/as_of")
        item["valid_now"] = (item["status"] == "active" and
                             (not item.get("valid_from") or item["valid_from"] <= today) and
                             (not item.get("valid_until") or item["valid_until"] >= today))
        item["evidence_type"] = ("历史原话" if item["status"] == "episode" else "旧版事实" if item["status"] == "superseded"
                                 else "不在当前有效期" if not item["valid_now"]
                                 else "日程计划，不证明实际状态" if item["body"].startswith("周期日程（")
                                 else "观察与推测" if item.get("kind") == "观察" else "已有笔记" if item.get("source") == "legacy" else "已确认记录")
        item["queried_as_of"] = as_of
        return item

    def search(self, query="", *, limit=6, history=False, as_of=""):
        self._check()
        if not isinstance(query, str) or len(query) > 1200 or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("检索词最多1200字，数量须为1～20")
        if self.grants is not None:
            if history or as_of:
                raise ValueError("子任务不开放历史全库检索")
            rows = []
            for key in self.grants:
                try:
                    rows.append(self._item(key))
                except ValueError:
                    continue
            rows = ranked_notes(rows, query) if query.strip() else rows
        elif self.service.knowledge.rag is not None:
            rows = self.service.knowledge.rag.search(query, limit=limit, history=history, as_of=as_of)
        else:
            rows = self.service.knowledge.notes(query)[:limit]
        result = []
        for row in rows[:limit]:
            try:
                item = self._item(row["id"], history=history, as_of=as_of)
            except ValueError:
                continue
            if (row.get("digest") and row["digest"] != item.get("digest")) or ("body" in row and row["body"] != item["body"]):
                continue  # 不把检索时的旧节选挂到后来修改的新版本上。
            self.seen[item["id"]] = fingerprint(item)
            keys = ("id", "category", "title", "kind", "status", "entity", "event_at", "valid_from", "valid_until",
                    "source", "quote", "valid_now", "evidence_type", "queried_as_of")
            brief = {k: item.get(k, "") for k in keys}
            brief.update(excerpt=str(row.get("excerpt", item["body"]))[:420], part=row.get("part", 0))
            result.append(brief)
        return result

    def read(self, key, *, history=False, as_of="", offset=0, limit=6000):
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 6000:
            raise ValueError("offset须为非负整数，limit须为1～6000")
        item = self._item(key, history=history, as_of=as_of)
        self.seen[item["id"]] = fingerprint(item)
        body = item["body"]
        item.update(body=body[offset:offset + limit], offset=offset, total_characters=len(body),
                    next_offset=offset + limit if offset + limit < len(body) else None)
        return item

    def fork(self, memory_ids=None):
        self._check()
        ids = [] if memory_ids is None else memory_ids
        if self.grants is not None or not isinstance(ids, list) or len(ids) > 8 or any(not isinstance(k, str) for k in ids):
            raise ValueError("子任务最多接收主任务提供的8条记忆ID")
        grants = {}
        for key in dict.fromkeys(ids):
            item = self._item(key)
            identity = item["id"]
            if (self.seen.get(identity) != fingerprint(item) or item["status"] != "active"
                    or SENSITIVE.search(item["body"] + item.get("quote", "") + item["title"])):
                raise ValueError("只能交付主任务已读取且版本未变的当前非敏感记录")
            grants[identity] = fingerprint(item)
        return MemoryAccess(self.service, "", self.session_id, self.turn_id, self.enabled, False,
                            self.current, grants=grants)

    def prompt(self, query, limit=1000):
        try:
            self._check()
        except ValueError:
            return POLICY + "\n本轮不调用个人记忆。"
        if self.grants is not None:
            raise ValueError("子任务仅按授权ID读取，不加载主任务记忆提示")
        text = self.service.knowledge.prompt(query, limit=limit)
        for key in re.findall(r"\[([A-Za-z0-9_:-]{4,})\]", text)[:20]:
            try:
                item = self._item(key)
                self.seen[item["id"]] = fingerprint(item)
            except ValueError:
                continue
        return text

    def propose(self, values):
        self._check()
        if not self.can_write or self.grants is not None:
            raise ValueError("本任务没有记忆写入权限")
        rag = self.service.knowledge.rag
        if rag is None:
            raise ValueError("自动写入需要启用个人记忆库，以保留用户原话及确认状态")
        return rag.propose(dict(values), self.request, self.session_id, self.turn_id)

    def capture(self):
        self._check()
        if self.can_write and self.grants is None and self.service.knowledge.rag is not None:
            self.service.knowledge.rag.capture(self.request, self.session_id, self.turn_id)

    def observe(self, context=""):
        self._check()
        if self.can_write and self.grants is None and self.service.knowledge.rag is not None:
            self.service.knowledge.rag.observe(self.request, self.session_id, self.turn_id, context=context)

    def daily_read(self, day):
        options = self._check()
        if self.grants is not None or options.get("history", True) is not True:
            raise ValueError("本任务没有每日原话读取权限")
        if self.service.daily is None:
            raise ValueError("每日记忆暂不可用")
        return self.service.daily.read_sources(str(day or ""))
