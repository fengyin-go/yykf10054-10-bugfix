"""告警策略领域服务：告警必须引用唯一一笔实际越界参数。

只有对应预测已确认、且没有转人工研判时，告警才允许确认；否则提示先办理
人工研判，避免把低置信度半成品当作最终告警。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.store import store


class AlarmService(BaseModuleService):
    MODULE = "alarm"
    ENTITY = "告警"
    OPERATION_TERM = "策略确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["策略编号", "告警级别", "通知方式", "触发条件", "负责人", "附注"]
    REQUIRED_FIELDS = ["策略编号", "告警级别", "通知方式"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"策略确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id, action):
        entry = store.find(self.MODULE, entry_id)
        if entry is not None and action == "策略确认":
            blocked = self._confirm_block_reason(entry)
            if blocked:
                return None, blocked
        return super()._run_action(entry_id, action)

    def _confirm_block_reason(self, entry) -> str | None:
        if entry.get("来源提交编号") and not entry.get("关联参数ID"):
            return "该告警尚未引用实际越界参数，不能确认"
        prediction_code = entry.get("关联预测编号") or ""
        if prediction_code:
            prediction = next(
                (row for row in store.rows("prediction")
                 if row.get("预测编号") == prediction_code),
                None,
            )
            if prediction is None:
                return f"关联预测 {prediction_code} 不存在，不能确认告警"
            if prediction.get("status") != "已确认":
                return f"关联预测 {prediction_code} 尚未确认，不能确认告警"
            receipt = prediction.get("来源提交编号") or ""
            review = next(
                (row for row in store.rows("review")
                 if receipt and row.get("来源提交编号") == receipt),
                None,
            )
            if review is not None and review.get("status") != "已确认":
                return f"人工研判 {review.get('研判编号','')} 尚未完成，不能把低置信度预测当作已确认故障告警"
        return None

    def create_message(self, entry) -> str:
        if entry is None:
            return "未找到该提交编号的办理结果"
        return f"告警策略 {entry.get('策略编号','')} 已登记"
