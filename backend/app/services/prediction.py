"""诊断预测领域服务：确认异常预测时必须能追溯到实际越界参数。

低置信度预测先转人工研判，不能被当作已确认故障；预测确认要求关联参数以及
（低置信度时）人工研判结论都已到位。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.store import store


class PredictionService(BaseModuleService):
    MODULE = "prediction"
    ENTITY = "预测"
    OPERATION_TERM = "预测确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["预测编号", "设备编号", "预测故障", "置信度值", "负责人", "附注"]
    REQUIRED_FIELDS = ["预测编号", "设备编号", "预测故障"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"预测确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id, action):
        entry = store.find(self.MODULE, entry_id)
        if entry is not None and action == "预测确认":
            blocked = self._confirm_block_reason(entry)
            if blocked:
                return None, blocked
        return super()._run_action(entry_id, action)

    def _confirm_block_reason(self, entry) -> str | None:
        if entry.get("来源提交编号") and not entry.get("关联参数ID"):
            return "该预测尚未关联实际越界参数，不能确认"
        if (entry.get("处置状态") or "") == "待人工研判":
            review = self._review_for(entry)
            if review is None:
                return "置信度不足，等待人工研判，不能作为已确认故障告警"
            if review.get("status") != "已确认":
                return f"人工研判 {review.get('研判编号','')} 尚未确认，不能确认预测"
        return None

    @staticmethod
    def _review_for(entry):
        receipt = entry.get("来源提交编号") or ""
        if not receipt:
            return None
        return next(
            (row for row in store.rows("review")
             if row.get("来源提交编号") == receipt),
            None,
        )
