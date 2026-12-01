"""重放申请领域服务：核准动作必须读取节点连续进度凭证。"""
from __future__ import annotations

from app.progress import (
    ProgressError,
    apply_replay_evaluation,
    normalize_node,
    parse_sequence,
    progress_service,
)
from app.services.base import BaseModuleService


class ReplayService(BaseModuleService):
    MODULE = "replay"
    ENTITY = "重放申请"
    OPERATION_TERM = "核准重放"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "节点名称",
        "起始序号",
        "截止序号",
        "重放原因",
        "登记编号",
        "负责人",
        "生效版本",
        "附注",
    ]
    REQUIRED_FIELDS = ["起始序号", "截止序号", "重放原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"核准重放": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id: int, action: str):
        if action != "核准重放":
            return super()._run_action(entry_id, action)

        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        node = normalize_node(entry.get("节点名称"))
        if not node:
            return None, "重放申请缺少「节点名称」，无法读取该节点的连续进度凭证"

        try:
            start, _ = parse_sequence(entry.get("起始序号"), field="起始序号")
            end, _ = parse_sequence(entry.get("截止序号"), field="截止序号")
            evaluation = progress_service.evaluate_replay(node, start, end)
            decision = apply_replay_evaluation(entry, evaluation, actor="值班员")
        except ProgressError as exc:
            return None, exc.message

        return entry, decision["message"]
