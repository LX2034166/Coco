"""并发、依赖、共享预算与真实适配层计数；HTTP/模型均为模拟。"""
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from butler import engine as engine_module, model_client
import agent
import tools
from agent_schedule import TaskBudget, BudgetExceeded, run_tasks, batch_result
from task_result import TaskResult
from test_learning import EngineFixture


def wire(text="结论", calls=None):
    delta = {"tool_calls": calls} if calls else {"content":text}
    data = dict(choices=[dict(delta=delta,finish_reason="tool_calls" if calls else "stop")],
                usage=dict(prompt_tokens=20,completion_tokens=10))
    return io.BytesIO(("data: "+json.dumps(data)+"\n\ndata: [DONE]\n\n").encode())


class BudgetTests(unittest.TestCase):
    def budget(self, **cfg):
        return TaskBudget(cfg,threading.Event())

    def test_actual_usage_settles_and_reservations_are_released_on_error(self):
        budget=self.budget(subagent_token_limit=1000,subagent_output_tokens=200)
        budget.start_task()
        result=budget.perform(lambda *args:dict(usage=dict(input_tokens=30,output_tokens=10)),{},[],[],Mock())
        self.assertEqual(budget.snapshot()["tokens"],40)
        self.assertEqual(budget.reserved,0)
        with self.assertRaises(RuntimeError):
            budget.perform(Mock(side_effect=RuntimeError("synthetic")),{},[],[],Mock())
        self.assertEqual(budget.reserved,0)
        self.assertTrue(budget.snapshot()["estimated"])

    def test_concurrent_reservations_do_not_overcommit_estimated_budget(self):
        budget=self.budget(subagent_token_limit=1000,subagent_output_tokens=700)
        budget.start_task()
        gate=threading.Barrier(2,timeout=2)
        allocated=[]
        def transport(cfg,*_):
            allocated.append(cfg["max_tokens"])
            gate.wait()
            return dict(usage=dict(input_tokens=20,output_tokens=10))
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(budget.perform,transport,{},[],[],Mock()) for _ in range(2)]
            for future in futures:future.result(timeout=3)
        self.assertLessEqual(sum(allocated),1000)
        self.assertEqual(budget.requests,2)
        self.assertEqual(budget.tokens,60)

    def test_request_task_token_deadline_and_close_limits(self):
        budget=self.budget(subagent_task_limit=1,subagent_request_limit=1,subagent_token_limit=200)
        budget.start_task()
        with self.assertRaises(BudgetExceeded):budget.start_task()
        budget.perform(lambda *_:dict(usage=dict(input_tokens=2,output_tokens=2)),{},[],[],Mock())
        with self.assertRaisesRegex(BudgetExceeded,"预算"):budget.reserve({},[],[])
        tiny=self.budget(subagent_token_limit=1)
        tiny.start_task()
        with self.assertRaises(BudgetExceeded):tiny.reserve({},[],[])
        budget.close()
        with self.assertRaises(BudgetExceeded):budget.check()
        with patch("agent_schedule.time.monotonic",return_value=0):
            timed=self.budget(subagent_total_timeout_sec=1)
            timed.start_task()
        with patch("agent_schedule.time.monotonic",return_value=2):
            with self.assertRaises(BudgetExceeded):timed.check()

    def test_transport_gate_counts_each_retry_and_stops_before_extra_http(self):
        budget=self.budget(subagent_request_limit=2)
        budget.start_task()
        cfg=dict(model="fake",base_url="https://example.test/v1",_subagent_readonly=True,_subagent_budget=budget)
        with patch.object(model_client,"open_request",side_effect=[model_client.ModelFailure("temporary"),wire()]) as request:
            result=engine_module.llm.stream_chat(cfg,[dict(role="user",text="查询")],[],Mock())
        self.assertEqual(result["text"],"结论")
        self.assertEqual(request.call_count,2)
        self.assertEqual(budget.requests,2)
        with patch.object(model_client,"open_request") as request:
            with self.assertRaises(engine_module.llm.LLMError):
                engine_module.llm.stream_chat(cfg,[dict(role="user",text="查询")],[],Mock())
        request.assert_not_called()
        self.assertEqual(budget.reserved,0)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent.parent/"tmp")
        self.rt=tools.ToolRuntime(dict(model="fake",base_url="https://example.test/v1"),self.tmp.name,Mock(),threading.Event(),"test")

    def tearDown(self):
        self.tmp.cleanup()

    def tasks(self):
        return [dict(id="a",prompt="任务A"),dict(id="b",prompt="任务B"),dict(id="c",prompt="任务C")]

    def test_two_independent_workers_overlap_and_results_stay_in_input_order(self):
        gate=threading.Barrier(2,timeout=2)
        lock=threading.Lock()
        active=[0,0]
        def worker(rt,prompt,*args,**kw):
            with lock:
                active[0]+=1
                active[1]=max(active)
            try:
                if prompt in ("任务A","任务B"):gate.wait()
                return TaskResult("completed",prompt)
            finally:
                with lock:active[0]-=1
        with patch.object(agent,"run_subagent",side_effect=worker):
            result=run_tasks(self.rt,self.tasks())
        self.assertEqual(active[1],2)
        self.assertEqual([key for key,_ in result],["a","b","c"])
        self.assertTrue(all(r.ok for _,r in result))

    def test_dependency_waits_and_only_receives_declared_predecessor(self):
        done=[]
        tasks=[dict(id="a",prompt="A"),dict(id="b",prompt="B"),dict(id="c",prompt="C",depends_on=["a"])]
        def worker(rt,prompt,*args,**kw):
            if prompt.startswith("C"):
                self.assertIn("A",done)
                self.assertIn("结论A",prompt)
                self.assertNotIn("结论B",prompt)
            done.append(prompt[0])
            return TaskResult("completed","结论"+prompt[0])
        with patch.object(agent,"run_subagent",side_effect=worker):result=run_tasks(self.rt,tasks)
        self.assertTrue(all(r.ok for _,r in result))

    def test_failed_dependency_skips_followup_without_model_request(self):
        tasks=[dict(id="a",prompt="A"),dict(id="b",prompt="B",depends_on=["a"])]
        with patch.object(agent,"run_subagent",return_value=TaskResult("failed","失败")) as worker:
            result=run_tasks(self.rt,tasks)
        worker.assert_called_once()
        self.assertEqual(result[1][1].error_code,"dependency_failed")

    def test_invalid_graph_is_rejected_before_workers_start(self):
        cases=[[dict(id="a",prompt="A",depends_on=["a"])],
               [dict(id="a",prompt="A",depends_on=["missing"])],
               [dict(id="a",prompt="A"),dict(id="a",prompt="B")],
               [dict(id="a",prompt="A",depends_on=["b"]),dict(id="b",prompt="B",depends_on=["a"])]]
        with patch.object(agent,"run_subagent") as worker:
            for tasks in cases:
                with self.assertRaises(ValueError):run_tasks(self.rt,tasks)
        worker.assert_not_called()

    def test_stop_returns_while_blocked_worker_is_still_unwinding(self):
        entered,release=threading.Event(),threading.Event()
        def worker(*args,**kw):
            entered.set()
            release.wait(2)
            return TaskResult("completed","迟到结论")
        def stop():
            if entered.wait(2):self.rt.abort.set()
        stopper=threading.Thread(target=stop)
        stopper.start()
        try:
            with patch.object(agent,"run_subagent",side_effect=worker):
                result=run_tasks(self.rt,self.tasks())
            self.assertTrue(all(r.status=="cancelled" for _,r in result))
            self.assertNotIn("迟到结论",str(result))
        finally:
            release.set()
            stopper.join(2)
            for thread in list(threading.enumerate()):
                if thread.name.startswith("coco-agent-"):thread.join(2)

    def test_single_and_batch_calls_share_budget_across_waves(self):
        self.rt.cfg["subagent_task_limit"]=2
        with patch.object(model_client,"open_request",side_effect=lambda *_:wire()) as request:
            ok,output=agent.dispatch(self.rt,"subagent",dict(prompt="第一项"))
            self.assertTrue(ok)
            self.assertEqual(json.loads(output)["status"],"completed")
            result=batch_result(self.rt,[dict(id="second",prompt="第二项"),dict(id="third",prompt="第三项")])
        self.assertEqual(result.status,"partial")
        self.assertEqual(request.call_count,2)
        self.assertEqual(self.rt.cfg["_subagent_budget"].tasks,2)
        self.assertIn("budget_tasks",str(result.evidence))

    def test_child_cannot_dispatch_batch_or_write(self):
        child=self.rt.child()
        for name in ("subagents","subagent","pwsh","write","personal_memory_propose"):
            self.assertFalse(agent.dispatch(child,name,{})[0])

    def test_cancelled_workers_keep_global_slots_until_their_reads_finish(self):
        import agent_schedule
        first_entered,release,waiting=threading.Event(),threading.Event(),threading.Event()
        lock=threading.Lock()
        active=[0,0]
        second_entered=threading.Event()
        outcomes={}
        other=tools.ToolRuntime(dict(self.rt.cfg),self.tmp.name,Mock(),threading.Event(),"second")
        slots=agent_schedule._slots
        def acquire(*args,**kw):
            value=slots.acquire(*args,**kw)
            if not value and threading.current_thread().name=="second-batch":waiting.set()
            return value
        def worker(rt,*args,**kw):
            with lock:
                active[0]+=1
                active[1]=max(active)
                if active[0]==2:first_entered.set()
            try:
                if rt is self.rt:
                    release.wait(3)
                else:
                    second_entered.set()
                return TaskResult("completed","读取完成")
            finally:
                with lock:active[0]-=1
        def schedule(rt,key):
            outcomes[key]=run_tasks(rt,self.tasks()[:2])
        first=threading.Thread(target=schedule,args=(self.rt,"first"),name="first-batch")
        second=threading.Thread(target=schedule,args=(other,"second"),name="second-batch")
        with patch.object(agent,"run_subagent",side_effect=worker), patch.object(
                agent_schedule,"_slots",Mock(acquire=acquire,release=slots.release)):
            try:
                first.start()
                self.assertTrue(first_entered.wait(2))
                self.rt.abort.set()
                first.join(2)
                self.assertFalse(first.is_alive())
                self.assertTrue(all(r.status=="cancelled" for _,r in outcomes["first"]))
                second.start()
                self.assertTrue(waiting.wait(2))
                self.assertFalse(second_entered.is_set())
                release.set()
                second.join(2)
                self.assertFalse(second.is_alive())
                self.assertTrue(all(r.ok for _,r in outcomes["second"]))
                self.assertEqual(active[1],2)
            finally:
                release.set()
                self.rt.abort.set()
                other.abort.set()
                for thread in (first,second):
                    if thread.ident is not None:thread.join(2)
                for thread in list(threading.enumerate()):
                    if thread.name.startswith("coco-agent-"):thread.join(2)

    def test_budget_close_during_task_admission_returns_cancelled_without_model(self):
        budget=TaskBudget(self.rt.cfg,self.rt.abort)
        self.rt.cfg["_subagent_budget"]=budget
        start=budget.start_task
        def close_after_start():
            start()
            budget.close()
        with patch.object(budget,"start_task",side_effect=close_after_start), patch.object(
                agent.llm,"stream_chat") as model:
            result=agent.run_subagent(self.rt,"查询","测试")
        self.assertEqual(result.status,"cancelled")
        self.assertEqual(result.error_code,"cancelled")
        model.assert_not_called()

    def test_request_limit_preserves_actual_tool_receipt_without_another_http(self):
        self.rt.cfg["subagent_request_limit"]=1
        Path(self.tmp.name,"sample.txt").write_text("原文",encoding="utf-8")
        call=dict(index=0,id="read",function=dict(name="read",arguments=json.dumps(dict(file_path="sample.txt"))))
        with patch.object(model_client,"open_request",return_value=wire(calls=[call])) as request:
            result=agent.run_subagent(self.rt,"读取样本","测试")
        self.assertEqual(result.status,"partial")
        self.assertEqual(result.error_code,"budget_requests")
        self.assertTrue(result.evidence[0]["ok"])
        self.assertEqual(request.call_count,1)


class TurnTests(EngineFixture):
    def test_turns_use_separate_budgets_and_close_them_after_return(self):
        budgets=[]
        def run(session,cfg,*args):
            budgets.append(cfg["_subagent_budget"])
            cfg["_subagent_budget"].start_task()
            return dict(ok=True,steps=1)
        cfg=dict(model="fake")
        with patch.object(agent,"_run_turn",side_effect=run):
            for _ in range(2):agent.run_turn(self.engine.session,cfg,Mock(),threading.Event(),None)
        self.assertIsNot(budgets[0],budgets[1])
        self.assertTrue(all(b.closed and b.tasks==1 for b in budgets))
        self.assertNotIn("_subagent_budget",cfg)

    def test_plain_chat_still_uses_one_model_request(self):
        self.engine.cfg=dict(model="fake",workspace=str(self.dir),tools_enabled=True,max_steps=3)
        def fake(cfg,messages,tools,event):
            event("content","你好")
            return dict(text="你好",tool_calls=[])
        with patch.object(model_client,"stream_chat",side_effect=fake) as model:
            self.engine.submit("你好")
            self.finish()
        self.assertEqual(model.call_count,1)

    def test_batch_tool_integrates_with_normal_turn_and_persists_each_result(self):
        self.engine.cfg=dict(model="fake",base_url="https://example.test/v1",workspace=str(self.dir),tools_enabled=True,max_steps=3)
        lock=threading.Lock()
        root_calls=[0]
        def response(cfg,route,payload):
            if cfg.get("_subagent_readonly"):
                return wire("子任务已查明")
            with lock:
                root_calls[0]+=1
                first=root_calls[0]==1
            if first:
                tasks=[dict(id="a",prompt="A"),dict(id="b",prompt="B")]
                return wire(calls=[dict(index=0,id="batch",function=dict(name="subagents",arguments=json.dumps(dict(tasks=tasks))))])
            return wire("汇总完成")
        with patch.object(model_client,"open_request",side_effect=response):
            self.engine.submit("并行查两项")
            self.finish()
        self.assertEqual(self.engine._turn_reply,["汇总完成"])
        receipts=[m for m in self.engine.session["messages"] if m["role"]=="tool"]
        batch=json.loads(receipts[0]["text"])
        self.assertEqual(batch["status"],"completed")
        self.assertEqual(batch["evidence"][0]["budget"]["requests"],2)
        self.assertEqual([r["task_id"] for r in batch["evidence"][1:]],["a","b"])
