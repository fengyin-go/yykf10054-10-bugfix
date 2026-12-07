"""运行参数领域服务：登记越界参数并派生诊断预测、告警策略或人工研判。

登记和派生记录必须在同一个可追踪的办理流程里完成：
- 参数先落库并标记“办理中”，再用同一提交编号生成预测/告警/研判；
- 重复提交按提交编号找回唯一办理结果，不再重复生成记录；
- 若后续步骤中断，重试时只补齐缺失的记录，不把半成品当作最终告警。
"""
from __future__ import annotations

import hashlib

from app.model import evaluate_parameter, parse_range
from app.services.base import BaseModuleService
from app.store import store

SUBMISSION_FIELDS = ("提交编号", "办理编号", "回执编号", "request_id", "idempotency_key")
CANONICAL_FIELDS = ("参数编号", "参数名称", "当前数值", "正常范围", "症状", "负责人")


def _next_id(rows) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


class ParameterService(BaseModuleService):
    MODULE = "parameter"
    ENTITY = "参数"
    OPERATION_TERM = "参数确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["参数编号", "参数名称", "当前数值", "正常范围", "症状", "负责人", "附注"]
    REQUIRED_FIELDS = ["参数编号", "参数名称", "当前数值"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"参数确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ---------- 登记入口 -------------------------------------------------

    def create_entry(self, values):
        """登记参数；同一提交编号只产生一笔办理结果。"""
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        receipt = self._submission_key(values)
        duplicate = False
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            existing = next(
                (row for row in rows if row.get("提交编号") == receipt), None
            )
            if existing is None:
                entry = {"id": _next_id(rows)}
                entry.update({field: values.get(field) for field in self.LIST_FIELDS})
                entry["症状"] = str(values.get("症状") or entry.get("附注") or "").strip()
                entry["status"] = self.STATUS_ORDER[0]
                entry["pending"] = True
                entry["abnormal"] = False
                entry["提交编号"] = receipt
                entry["办理状态"] = "办理中"
                entry["办理说明"] = "参数已登记，正在生成诊断结果"
                entry["分类结果"] = ""
                entry["分类置信度"] = ""
                entry["关联预测编号"] = ""
                entry["关联告警编号"] = ""
                entry["关联研判编号"] = ""
                rows.append(entry)
                existing = entry
            else:
                duplicate = True

        # 首次登记和中断后的重试都走同一条幂等办理流程。
        entry = self._process(existing["id"])
        if entry is not None:
            entry["重复提交"] = duplicate
        return entry, []

    # ---------- 办理流程 -------------------------------------------------

    def _process(self, entry_id: int):
        current = self._finalization_state(entry_id)
        if current and current.get("办理状态") in ("已完成", "已转人工研判"):
            return current

        analysis = self._analyze(entry_id)
        if analysis is None:
            return self._mark(entry_id, "已完成", "参数数值或正常范围无法解析，未生成异常预测或告警")
        if not analysis["abnormal"]:
            return self._mark(entry_id, "已完成", "当前数值处于正常范围内，未生成异常预测或告警")

        # 第一步：生成/复用诊断预测（后续告警失败时重试也只补缺口）。
        try:
            prediction = self._ensure_prediction(entry_id, analysis)
        except Exception:
            return self._mark(entry_id, "办理中", "诊断预测写入失败，请使用同一提交编号重试")
        if prediction is None:
            return self._mark(entry_id, "办理中", "诊断预测正在办理，请使用同一提交编号查询")

        # 第二步：置信度不足转人工研判；足够时生成对应告警策略。
        try:
            if analysis["needs_review"]:
                outcome = self._ensure_review(entry_id, prediction, analysis)
                if outcome is None:
                    return self._mark(entry_id, "办理中", "人工研判记录正在办理，请使用同一提交编号查询")
                return self._mark(
                    entry_id,
                    "已转人工研判",
                    f"置信度 {analysis['confidence']} 低于阈值，已转人工研判",
                )
            alarm = self._ensure_alarm(entry_id, prediction, analysis)
            if alarm is None:
                return self._mark(entry_id, "办理中", "告警策略正在办理，请使用同一提交编号查询")
            return self._mark(
                entry_id,
                "已完成",
                f"异常预测 {prediction.get('预测编号')} 与告警策略 {alarm.get('策略编号')} 已生成",
            )
        except Exception:
            return self._mark(entry_id, "办理中", "告警或研判结果写入失败，请使用同一提交编号重试")

    def _analyze(self, entry_id: int) -> dict | None:
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None
            if not str(entry.get("当前数值") or "").strip():
                return None
            bounds = parse_range(str(entry.get("正常范围") or ""))
            if bounds is None:
                return None
            analysis = evaluate_parameter(
                entry.get("当前数值"),
                entry.get("正常范围"),
                str(entry.get("症状") or entry.get("附注") or ""),
            )
            entry["分类结果"] = analysis.get("category") or ""
            entry["分类置信度"] = str(analysis.get("confidence") or 0.0)
            return analysis

    def _ensure_prediction(self, entry_id: int, analysis: dict):
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None
            receipt = entry.get("提交编号") or ""
            with store.edit("prediction"):
                rows = store.rows("prediction")
                prediction = next(
                    (row for row in rows if row.get("来源提交编号") == receipt), None
                )
                if prediction is None:
                    pid = _next_id(rows)
                    prediction = {
                        "id": pid,
                        "预测编号": f"PR-{pid}",
                        "设备编号": self._device_code(entry),
                        "预测故障": analysis["category"],
                        "置信度值": str(analysis["confidence"]),
                        "关联参数编号": entry.get("参数编号", ""),
                        "关联参数ID": str(entry.get("id")),
                        "来源提交编号": receipt,
                        "处置状态": "待人工研判" if analysis["needs_review"] else "待确认",
                        "负责人": entry.get("负责人", ""),
                        "附注": (
                            f"来源参数 {entry.get('参数编号','')}(ID={entry.get('id')}); "
                            f"症状={analysis.get('symptom','')}; 当前={entry.get('当前数值','')}, "
                            f"正常范围={entry.get('正常范围','')}"
                        ),
                        "status": "待确认",
                        "pending": True,
                        "abnormal": True,
                    }
                    rows.append(prediction)
                else:
                    # 重试时按当前分类结果校正，确保预测引用这笔越界参数。
                    prediction["关联参数编号"] = entry.get("参数编号", "")
                    prediction["关联参数ID"] = str(entry.get("id"))
                    prediction["预测故障"] = analysis["category"]
                    prediction["置信度值"] = str(analysis["confidence"])
                    prediction["处置状态"] = (
                        "待人工研判" if analysis["needs_review"] else prediction.get("处置状态", "待确认")
                    )
                entry["关联预测编号"] = prediction.get("预测编号", "")
                entry["办理状态"] = "办理中"
                entry["办理说明"] = "诊断分类已完成，正在办理告警或研判结果"
            entry["分类结果"] = analysis["category"]
            entry["分类置信度"] = str(analysis["confidence"])
            return dict(prediction)

    def _ensure_alarm(self, entry_id: int, prediction: dict, analysis: dict):
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None
            receipt = entry.get("提交编号") or ""
            with store.edit("alarm"):
                rows = store.rows("alarm")
                alarm = next(
                    (row for row in rows if row.get("来源提交编号") == receipt), None
                )
                if alarm is None:
                    aid = _next_id(rows)
                    alarm = {
                        "id": aid,
                        "策略编号": f"AL-{aid}",
                        "告警级别": "重要",
                        "通知方式": "系统通知",
                        "触发条件": (
                            f"参数{entry.get('参数编号','')}(ID={entry.get('id')}) "
                            f"当前={entry.get('当前数值','')} 超出正常范围 {entry.get('正常范围','')}"
                        ),
                        "关联参数编号": entry.get("参数编号", ""),
                        "关联参数ID": str(entry.get("id")),
                        "关联预测编号": prediction.get("预测编号", ""),
                        "来源提交编号": receipt,
                        "负责人": entry.get("负责人", ""),
                        "附注": f"对应诊断预测 {prediction.get('预测编号','')}，故障类型 {analysis['category']}",
                        "status": "待确认",
                        "pending": True,
                        "abnormal": True,
                    }
                    rows.append(alarm)
                entry["关联告警编号"] = alarm.get("策略编号", "")
            return dict(alarm)

    def _ensure_review(self, entry_id: int, prediction: dict, analysis: dict):
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None
            receipt = entry.get("提交编号") or ""
            with store.edit("review"):
                rows = store.rows("review")
                review = next(
                    (row for row in rows if row.get("来源提交编号") == receipt), None
                )
                if review is None:
                    rid = _next_id(rows)
                    review = {
                        "id": rid,
                        "研判编号": f"RV-{rid}",
                        "原预测项": prediction.get("预测编号", ""),
                        "研判意见": (
                            f"模型对症状「{analysis.get('symptom','')}」的分类 "
                            f"{analysis['category']} 置信度 {analysis['confidence']} 低于阈值，"
                            "不能作为已确认故障告警，需人工研判"
                        ),
                        "最终结论": "待研判",
                        "关联参数编号": entry.get("参数编号", ""),
                        "关联参数ID": str(entry.get("id")),
                        "关联预测编号": prediction.get("预测编号", ""),
                        "来源提交编号": receipt,
                        "负责人": entry.get("负责人", ""),
                        "附注": f"来源参数 {entry.get('参数编号','')}(ID={entry.get('id')})",
                        "status": "待确认",
                        "pending": True,
                        "abnormal": False,
                    }
                    rows.append(review)
                entry["关联研判编号"] = review.get("研判编号", "")
            return dict(review)

    def _mark(self, entry_id: int, state: str, note: str):
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None
            entry["办理状态"] = state
            entry["办理说明"] = note
            return dict(entry)

    def _finalization_state(self, entry_id: int) -> dict | None:
        with store.edit(self.MODULE):
            entry = store.find(self.MODULE, entry_id)
            return dict(entry) if entry else None

    # ---------- 回执 -----------------------------------------------------

    @staticmethod
    def _device_code(entry: dict) -> str:
        explicit = str(entry.get("设备编号") or "").strip()
        if explicit:
            return explicit
        code = str(entry.get("参数编号") or "").strip()
        return code.split("-")[0] if "-" in code else code

    @staticmethod
    def _submission_key(values: dict) -> str:
        for field in SUBMISSION_FIELDS:
            explicit = str(values.get(field) or "").strip()
            if explicit:
                return explicit
        payload = "\u001f".join(
            str(values.get(field) or "").strip() for field in CANONICAL_FIELDS
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        return f"SUB-{digest}"

    def find_receipt_entry(self, receipt: str):
        return next(
            (row for row in store.rows(self.MODULE) if row.get("提交编号") == receipt),
            None,
        )

    def create_message(self, entry) -> str:
        if entry is None:
            return "未找到该提交编号的办理结果"
        state = entry.get("办理状态") or ""
        note = entry.get("办理说明") or ""
        submission = entry.get("提交编号") or ""
        prefix = "该提交已办理过：" if entry.get("重复提交") else ""
        if state == "已完成":
            prediction = entry.get("关联预测编号") or ""
            alarm = entry.get("关联告警编号") or ""
            if prediction and alarm:
                text = f"参数已登记，异常预测 {prediction}、告警策略 {alarm} 已生成，可核对"
            else:
                text = f"参数已登记，{note}"
        elif state == "已转人工研判":
            review = entry.get("关联研判编号") or ""
            prediction = entry.get("关联预测编号") or ""
            text = (
                f"参数已登记，预测 {prediction} 置信度不足，"
                f"已转人工研判 {review}，未生成确认故障告警"
            )
        else:
            text = f"参数已登记，{note or '诊断结果正在办理'}"
        return f"{prefix}{text}（提交编号 {submission}）"
