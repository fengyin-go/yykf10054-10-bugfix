"""人工研判领域服务：低置信度分类在此办理，不能直接当已确认故障告警。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.store import store


class ReviewService(BaseModuleService):
    MODULE = "review"
    ENTITY = "研判"
    OPERATION_TERM = "研判确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["研判编号", "原预测项", "研判意见", "最终结论", "负责人", "附注"]
    REQUIRED_FIELDS = ["研判编号", "原预测项", "研判意见"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"研判确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(self, entry_id, action):
        entry = store.find(self.MODULE, entry_id)
        if entry is not None and action == "研判确认":
            prediction_code = entry.get("原预测项") or ""
            prediction = next(
                (row for row in store.rows("prediction")
                 if row.get("预测编号") == prediction_code),
                None,
            )
            if prediction is None:
                return None, f"原预测项 {prediction_code} 不存在，无法确认研判"
            if not prediction.get("关联参数ID"):
                return None, "原预测项尚未关联实际越界参数，无法确认研判"
        return super()._run_action(entry_id, action)

    def create_message(self, entry) -> str:
        if entry is None:
            return "未找到该提交编号的办理结果"
        return f"研判 {entry.get('研判编号','')} 已登记"
