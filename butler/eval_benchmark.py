"""离线 RAG / 传输层 / 双引擎调度综合评测脚本（零外部 API 费用，可一键复现）。

运行方式：
    python -m butler.eval_benchmark
    python -m butler.eval_benchmark --json
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from butler.knowledge import KnowledgeStore
from butler.paths import install_agent_core
from butler.rag import PersonalMemory

install_agent_core()
import agent_schedule  # noqa: E402
from task_result import TaskResult  # noqa: E402


class SemanticConceptEmbedding:
    """确定性轻量语义嵌入桩：模拟中文同义词/语义空间（零外部网络依赖）。

    维度映射常见个人记忆语义主题，使“关键词不重合但语义相近”的查询能够由向量路召回，
    同时保留精确专有名词/数字标识由 FTS5 关键词路召回的互补优势。
    """

    CONCEPTS = [
        ("coffee", ["咖啡", "美式", "拿铁", "提神", "饮品", "喝什么", "espresso", "燕麦奶"]),
        ("allergy", ["过敏", "海鲜", "虾", "蟹", "忌口", "不能吃", "饮食禁忌"]),
        ("schedule", ["会议", "周会", "周三", "日程", "排期", "几点开会", "同步会"]),
        ("travel", ["出差", "机票", "上海", "行程", "航班", "酒店", "差旅"]),
        ("pet", ["猫", "布偶", "橘猫", "宠物", "铲屎", "主子", "喵"]),
        ("project", ["butler", "coco", "fastapi", "mcp", "langgraph", "架构", "项目", "面试"]),
        ("fitness", ["跑步", "健身", "半马", "配速", "夜跑", "运动", "锻炼"]),
        ("music", ["音乐", "歌单", "爵士", "后摇", "听歌", "专辑", "爵士乐"]),
        ("reading", ["读书", "书单", "ddia", "架构书", "技术书", "在看什么书"]),
        ("hardware", ["键盘", "显示器", "外设", "机械键盘", "4k", "办公桌", "设备"]),
        ("finance", ["预算", "报销", "月度", "费用", "花销", "上限"]),
        ("sleep", ["作息", "熬夜", "早睡", "静默", "睡眠", "十一点"]),
    ]

    def __init__(self) -> None:
        self.key = "eval-concept-v1"

    def identify(self) -> str:
        return self.key

    def encode(self, texts: list[str], *, query: bool = False, timeout: float = 1.5) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            lowered = str(text or "").lower()
            vec = [0.0] * len(self.CONCEPTS)
            for idx, (_name, cues) in enumerate(self.CONCEPTS):
                hits = sum(1 for cue in cues if cue in lowered)
                if hits:
                    vec[idx] = float(hits)
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0:
                vec = [v / norm for v in vec]
            out.append(vec)
        return out


def _build_eval_dataset(rag: PersonalMemory) -> dict[str, str]:
    """注入覆盖精确匹配、同义改写、时序过期、事实覆写、敏感拦截的黄金记忆集。"""
    ids: dict[str, str] = {}

    def put(name: str, item: dict[str, Any], **kw: Any) -> str:
        item_id = rag.save(item, **kw)
        ids[name] = item_id
        return item_id

    # 1. 同义改写 + 冲突覆写：旧记录喜欢美式，新记录改喝燕麦拿铁
    old_coffee = put(
        "coffee_old",
        dict(category="偏好", kind="偏好", title="咖啡偏好", body="以前习惯每天上午喝一杯冰美式。", entity="咖啡"),
        source="manual",
    )
    new_coffee = put(
        "coffee_new",
        dict(
            category="偏好",
            kind="偏好",
            title="咖啡偏好更新",
            body="现在戒冰美式了，改喝无糖燕麦拿铁。",
            entity="咖啡",
            supersedes=old_coffee,
        ),
        source="manual",
        status="pending",
    )
    rag.decide(new_coffee, "approve")

    # 2. 饮食禁忌（语义检索场景：查“聚餐忌口”命中“海鲜虾蟹过敏”）
    put(
        "allergy",
        dict(category="用户画像", kind="事实", title="饮食禁忌", body="对虾和蟹等带壳海鲜严重过敏。", entity="海鲜"),
        source="manual",
    )

    # 3. 时序过期事实 vs 当前有效事实
    put(
        "travel_expired",
        dict(
            category="当前事项",
            kind="事项",
            title="去年上海出差计划",
            body="2025年10月前往上海参加架构峰会。",
            entity="上海",
            valid_from="2025-10-01",
            valid_until="2025-10-15",
        ),
        source="manual",
    )
    put(
        "travel_active",
        dict(
            category="当前事项",
            kind="事项",
            title="本月上海出差安排",
            body="周四上午飞上海，入住陆家嘴附近酒店。",
            entity="上海",
            valid_from="2026-01-01",
            valid_until="2027-12-31",
        ),
        source="manual",
    )

    # 4. 精确专有名词（FTS5 强势场景：具体项目编号/型号/工号）
    put(
        "keyboard",
        dict(category="资料", kind="事实", title="主力外设型号", body="主力键盘是 HHKB Hybrid Type-S 静音版。", entity="HHKB"),
        source="manual",
    )
    put(
        "meeting",
        dict(category="当前事项", kind="事项", title="每周研发同步", body="每周三下午 15:00 固定开研发周会。", entity="周会"),
        source="manual",
    )
    put(
        "pet_cat",
        dict(category="人物", kind="事实", title="家里的猫咪", body="养了一只三岁的布偶猫，名叫年糕。", entity="年糕"),
        source="manual",
    )
    put(
        "project_stack",
        dict(
            category="项目",
            kind="事实",
            title="Butler 面试升级栈",
            body="Butler 架构升级采用 FastAPI、Pydantic v2、MCP 与 LangGraph 双引擎。",
            entity="Butler",
        ),
        source="manual",
    )
    put(
        "fitness",
        dict(category="偏好", kind="偏好", title="运动习惯", body="每周二和周四晚上在江边夜跑 5 公里，准备半马。", entity="夜跑"),
        source="manual",
    )
    put(
        "music",
        dict(category="偏好", kind="偏好", title="写代码听的歌", body="写代码时偏爱安静的纯音乐和后摇专辑。", entity="后摇"),
        source="manual",
    )
    put(
        "reading",
        dict(category="资料", kind="事实", title="最近在读的技术书", body="正在精读《数据密集型应用系统设计》(DDIA) 第七章事务隔离。", entity="DDIA"),
        source="manual",
    )
    put(
        "sleep",
        dict(category="偏好", kind="偏好", title="夜间静默时段", body="晚上 23:00 到早上 08:00 保持静默不主动打扰。", entity="作息"),
        source="manual",
    )

    # 5. 建立全量向量索引
    while rag.index_batch(size=8) > 0:
        pass
    return ids


def _eval_rag() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        settings_path = base / "settings.json"
        settings_path.write_text("{}", encoding="utf-8")
        knowledge = KnowledgeStore(base / "eval.sqlite3")
        backend = SemanticConceptEmbedding()
        rag = PersonalMemory(knowledge, settings_path, data_dir=base, backend=backend, start_worker=False)
        ids = _build_eval_dataset(rag)

        cases = [
            # (query, expected_id, forbidden_ids, tag)
            ("平时喝什么提神饮品", ids["coffee_new"], [ids["coffee_old"]], "semantic+supersede"),
            ("聚餐点菜有什么不能吃的", ids["allergy"], [], "semantic_synonym"),
            ("上海差旅住哪", ids["travel_active"], [ids["travel_expired"]], "temporal_valid"),
            ("HHKB Hybrid Type-S", ids["keyboard"], [], "exact_keyword"),
            ("每周同步会几点", ids["meeting"], [], "hybrid_entity"),
            ("家里主子叫什么名字", ids["pet_cat"], [], "semantic_synonym"),
            ("Butler 项目用了哪些框架", ids["project_stack"], [], "exact_entity"),
            ("平时怎么锻炼身体", ids["fitness"], [], "semantic_synonym"),
            ("编程的时候喜欢听什么", ids["music"], [], "semantic_synonym"),
            ("DDIA 事务隔离", ids["reading"], [], "exact_keyword"),
            ("什么时候不要发消息打扰", ids["sleep"], [], "semantic_synonym"),
            ("年糕是什么品种", ids["pet_cat"], [], "entity_boost"),
        ]

        modes = {}
        for mode_name, use_fts, use_semantic in (
            ("fts5_only", True, False),
            ("vector_only", False, True),
            ("hybrid_rrf", True, True),
        ):
            orig_fts = rag.fts
            rag.fts = use_fts
            hits_at_1 = 0
            hits_at_5 = 0
            mrr_sum = 0.0
            clean_conflict = 0
            total_conflict = 0
            latencies_ms: list[float] = []

            for query, expected_id, forbidden, _tag in cases:
                rag.query_cache.clear()
                t0 = time.perf_counter()
                # vector_only 模式下跳过无 FTS 时的 instr fallback，纯测试向量检索路径
                if not use_fts and use_semantic:
                    rows = _vector_only_search(rag, query, limit=5)
                else:
                    rows = rag.search(query, limit=5, semantic=use_semantic)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                returned_ids = [r["id"] for r in rows]
                if expected_id in returned_ids:
                    rank = returned_ids.index(expected_id) + 1
                    hits_at_5 += 1
                    mrr_sum += 1.0 / rank
                    if rank == 1:
                        hits_at_1 += 1
                if forbidden:
                    total_conflict += 1
                    if expected_id in returned_ids and not any(fid in returned_ids for fid in forbidden):
                        clean_conflict += 1

            rag.fts = orig_fts
            n = len(cases)
            modes[mode_name] = {
                "cases": n,
                "recall_at_1": round(hits_at_1 / n, 4),
                "recall_at_5": round(hits_at_5 / n, 4),
                "mrr": round(mrr_sum / n, 4),
                "temporal_conflict_acc": round(clean_conflict / total_conflict, 4) if total_conflict else 1.0,
                "avg_latency_ms": round(sum(latencies_ms) / n, 3),
            }
        return modes


def _vector_only_search(rag: PersonalMemory, query: str, limit: int = 5) -> list[dict[str, Any]]:
    import numpy as np

    today = time.strftime("%Y-%m-%d")
    qvec = np.asarray(rag.backend.encode([query], query=True)[0], dtype=np.float32)
    scored = []
    with rag.connect() as db:
        rows = db.execute(
            "SELECT v.vector, v.dimensions, m.* FROM personal_vectors v "
            "JOIN personal_chunks c ON c.id=v.chunk_id AND c.digest=v.digest "
            "JOIN personal_memories m ON m.id=c.memory_id "
            "WHERE m.status='active' AND (m.valid_from='' OR m.valid_from<=?) "
            "AND (m.valid_until='' OR m.valid_until>=?)",
            (today, today),
        ).fetchall()
    for row in rows:
        vec = np.frombuffer(row["vector"], dtype="<f4")
        sim = float(np.dot(vec, qvec))
        if sim >= 0.45:
            item = dict(row)
            item["score"] = sim
            scored.append(item)
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:limit]


def _eval_http_transport(rounds: int = 30) -> dict[str, Any]:
    """在本地回环 SSE 桩服务上对比 urllib 短连接 vs httpx Keep-Alive 连接池的吞吐与首字延迟。"""
    import httpx
    import urllib.request

    payload = b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):  # noqa: A002
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}/chat/completions"
    body = b'{"model":"bench","messages":[]}'
    headers = {"Content-Type": "application/json"}

    try:
        # 预热一次
        with httpx.Client() as warm:
            warm.post(url, content=body, headers=headers)

        t0 = time.perf_counter()
        for _ in range(rounds):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
        urllib_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        with httpx.Client(limits=httpx.Limits(max_keepalive_connections=8, max_connections=16)) as client:
            for _ in range(rounds):
                with client.stream("POST", url, content=body, headers=headers, timeout=5) as resp:
                    for _line in resp.iter_lines():
                        pass
        httpx_ms = (time.perf_counter() - t1) * 1000.0

        speedup = round(urllib_ms / httpx_ms, 2) if httpx_ms > 0 else 1.0
        return {
            "rounds": rounds,
            "urllib_total_ms": round(urllib_ms, 2),
            "urllib_avg_ms": round(urllib_ms / rounds, 3),
            "httpx_pool_total_ms": round(httpx_ms, 2),
            "httpx_pool_avg_ms": round(httpx_ms / rounds, 3),
            "speedup_ratio": speedup,
        }
    finally:
        server.shutdown()
        server.server_close()


def _eval_schedulers() -> dict[str, Any]:
    """在 4 节点菱形 DAG（A -> B, C -> D）上对比自研调度器与 LangGraph StateGraph。"""
    from butler.langgraph_scheduler import run_tasks as run_lg

    class FakeRT:
        def __init__(self, backend: str) -> None:
            self.cfg = {
                "_scheduler_backend": backend,
                "subagent_workers": 2,
                "subagent_task_limit": 6,
                "subagent_request_limit": 10,
                "subagent_token_limit": 48000,
                "subagent_total_timeout_sec": 30,
            }
            self.abort = threading.Event()
            self.events: list[dict[str, Any]] = []

        def emit(self, ev: dict[str, Any]) -> None:
            self.events.append(ev)

    diamond = [
        {"id": "a", "prompt": "step A"},
        {"id": "b", "prompt": "step B", "depends_on": ["a"]},
        {"id": "c", "prompt": "step C", "depends_on": ["a"]},
        {"id": "d", "prompt": "step D", "depends_on": ["b", "c"]},
    ]

    def fake_worker(_rt, spec, _prompt):
        time.sleep(0.015)
        return TaskResult("completed", f"done:{spec['id']}", steps=1)

    rt_lg = FakeRT("langgraph")
    t0 = time.perf_counter()
    lg_pairs, cp = run_lg(rt_lg, diamond, runner_fn=fake_worker, return_checkpoint=True)
    lg_ms = (time.perf_counter() - t0) * 1000.0

    # 自研调度器同样通过 mock run_subagent 跑同一菱形图
    import agent as core_agent

    orig_run = core_agent.run_subagent
    core_agent.run_subagent = lambda rt, prompt, desc, **kw: fake_worker(rt, {"id": desc}, prompt)
    try:
        rt_native = FakeRT("native")
        t1 = time.perf_counter()
        native_pairs = agent_schedule.run_tasks(rt_native, diamond)
        native_ms = (time.perf_counter() - t1) * 1000.0
    finally:
        core_agent.run_subagent = orig_run

    return {
        "native_dag": {
            "completed": sum(1 for _, r in native_pairs if r.ok),
            "total": len(native_pairs),
            "elapsed_ms": round(native_ms, 2),
        },
        "langgraph_stategraph": {
            "completed": sum(1 for _, r in lg_pairs if r.ok),
            "total": len(lg_pairs),
            "elapsed_ms": round(lg_ms, 2),
            "checkpoints_saved": cp["checkpoints"],
        },
    }


def run_all() -> dict[str, Any]:
    return {
        "rag_hybrid_eval": _eval_rag(),
        "http_transport_eval": _eval_http_transport(rounds=30),
        "scheduler_dual_engine_eval": _eval_schedulers(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Coco Butler Offline Architecture Benchmark")
    parser.add_argument("--json", action="store_true", help="Output raw JSON report")
    args = parser.parse_args(argv)
    report = run_all()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("=== 1. Hybrid Temporal RAG Benchmark (12 Scenarios) ===")
    print(f"{'Mode':<14} {'Recall@1':>10} {'Recall@5':>10} {'MRR':>8} {'Temporal/Conflict':>18} {'Avg(ms)':>10}")
    for mode, m in report["rag_hybrid_eval"].items():
        print(
            f"{mode:<14} {m['recall_at_1']*100:>9.1f}% {m['recall_at_5']*100:>9.1f}% "
            f"{m['mrr']:>8.3f} {m['temporal_conflict_acc']*100:>17.1f}% {m['avg_latency_ms']:>10.2f}"
        )

    print("\n=== 2. HTTP Streaming Transport Benchmark (Loopback SSE) ===")
    ht = report["http_transport_eval"]
    print(
        f"urllib short-conn ({ht['rounds']} reqs): {ht['urllib_total_ms']} ms "
        f"(avg {ht['urllib_avg_ms']} ms/req)"
    )
    print(
        f"httpx Keep-Alive ({ht['rounds']} reqs): {ht['httpx_pool_total_ms']} ms "
        f"(avg {ht['httpx_pool_avg_ms']} ms/req) -> {ht['speedup_ratio']}x speedup"
    )

    print("\n=== 3. Subagent Dual-Engine DAG Benchmark (4-Node Diamond) ===")
    sc = report["scheduler_dual_engine_eval"]
    print(f"Native Bounded DAG : {sc['native_dag']['completed']}/{sc['native_dag']['total']} ok in {sc['native_dag']['elapsed_ms']} ms")
    print(
        f"LangGraph StateGraph: {sc['langgraph_stategraph']['completed']}/{sc['langgraph_stategraph']['total']} ok "
        f"in {sc['langgraph_stategraph']['elapsed_ms']} ms (checkpoints={sc['langgraph_stategraph']['checkpoints_saved']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
