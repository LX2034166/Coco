"""主任务与子任务共用的结果契约；工具传输始终保留合法JSON。"""
from dataclasses import asdict, dataclass, field
import json


@dataclass
class TaskResult:
    status: str
    summary: str = ""
    evidence: list = field(default_factory=list)
    artifacts: list = field(default_factory=list)
    unresolved: list = field(default_factory=list)
    error_code: str = ""
    steps: int = 0

    def __post_init__(self):
        if self.status not in ("completed", "partial", "failed", "cancelled"):
            raise ValueError("任务状态无效")

    @property
    def ok(self):
        return self.status == "completed"

    def as_dict(self):
        return asdict(self)

    def to_json(self, limit=30000):
        value = self.as_dict()
        limit = max(256, int(limit))  # 即使配置过小，也保留完整状态信封。
        for stage in range(4):
            encoded = json.dumps(value, ensure_ascii=False)
            if len(encoded) <= limit:
                return encoded
            value["truncated"] = True
            if stage == 0:
                value["evidence"] = value["evidence"][:3]
                value["artifacts"] = value["artifacts"][:3]
                value["unresolved"] = value["unresolved"][:3]
                value["summary"] = value["summary"][:max(16, limit // 4)]
            elif stage == 1:
                value["evidence"] = []
                value["artifacts"] = []
                value["unresolved"] = ["结果已缩短，请由主代理核对原始回执。"]
            else:
                value = {"status": self.status, "truncated": True, "error_code": self.error_code[:40]}
        return json.dumps(value, ensure_ascii=False)
