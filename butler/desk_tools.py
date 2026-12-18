"""只可操作已导入书桌的曲目；模型不能自行导入文件或启动扬声器。"""
import json

NAMES = {"desk_read", "desk_arrange", "desk_leave"}


def schemas():
    def tool(name, description, properties, required):
        return {"type": "function", "function": {"name": name, "description": description,
                "parameters": {"type": "object", "properties": properties, "required": required,
                               "additionalProperties": False}}}
    return [
        tool("desk_read", "读取 Coco 书桌的曲目、歌单和留歌。信息来自标签与留言，未分析音频。", {
            "offset": {"type": "integer", "minimum": 0, "maximum": 200}}, []),
        tool("desk_arrange", "保存自己的选曲草稿。先读取最新 revision，仅使用已导入的曲目 ID；不要虚构听感。", {
            "track_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 12},
            "title": {"type": "string", "maxLength": 80}, "note": {"type": "string", "maxLength": 400},
            "revision": {"type": "integer"}}, ["track_ids", "title", "note", "revision"]),
        tool("desk_leave", "以 Coco 的身份给用户留一首已导入的歌及一句话。不能冒充用户留歌。", {
            "track_id": {"type": "string"}, "note": {"type": "string", "maxLength": 300},
            "revision": {"type": "integer"}}, ["track_id", "note", "revision"]),
    ]


def dispatch(store, name, args):
    if store is None or not store.enabled:
        return False, "本入口未启用 Coco 的书桌"
    if name == "desk_read":
        state = store.public_state()
        offset = args.get("offset", 0)
        if type(offset) is not int or not 0 <= offset <= 200:
            raise ValueError("曲目偏移量应为 0 到 200")
        state["total_tracks"] = len(state["tracks"])
        state["tracks"] = state["tracks"][offset:offset + 25]
        state["letters"] = state["letters"][-12:]
        state["episodes"] = state["episodes"][-3:]
        return True, json.dumps(state, ensure_ascii=False)
    revision = args.get("revision")
    if type(revision) is not int:
        raise ValueError("请先读取书桌的最新 revision")
    if name == "desk_arrange":
        store.arrange(args.get("track_ids"), args.get("title"), args.get("note"), revision)
    elif name == "desk_leave":
        store.leave(args.get("track_id"), args.get("note"), "coco", revision)
    else:
        return False, "未知的书桌工具"
    return True, "已保存到书桌；没有播放音乐。"
