"""故障分类模型

把越界运行参数的症状文本交给本地分类模型，并给出是否需要人工研判的判断。
"""
from __future__ import annotations

import re
from typing import Any

FAULT_KW = {"轴承故障":["振动异常","温度骤升","异响","磨损","游隙"],"润滑不良":["粘度下降","铁谱异常","油温过高","泡沫"],"电气故障":["短路","过载","绝缘","跳闸","电弧"],"密封失效":["泄漏","压力下降","密封圈","裂纹"]}
REVIEW_THRESHOLD = 0.6
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")


def classify(text:str)->dict[str,Any]:
    tl=text.lower();scores:dict[str,int]={}
    for cat,words in FAULT_KW.items():
        s=sum(1 for w in words if w.lower() in tl)
        if s>0:scores[cat]=s
    if not scores:return{"category":"未知","confidence":0.0}
    t=sum(scores.values());b=max(scores,key=scores.get)
    return{"category":b,"confidence":round(scores[b]/t,3)}


def should_review(c:float,t:float=REVIEW_THRESHOLD)->bool:return c<t


def parse_range(text: str) -> tuple[float, float] | None:
    """解析“10 至 30”“10-30”“10~30”等正常范围写法。"""
    if not text:
        return None
    numbers = [float(value) for value in _NUMBER.findall(text)]
    if len(numbers) < 2:
        return None
    low, high = numbers[0], numbers[1]
    if low > high:
        low, high = high, low
    return low, high


def to_number(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        numbers = _NUMBER.findall(text)
        return float(numbers[0]) if numbers else None


def evaluate_parameter(
    current: Any,
    normal_range: Any,
    symptom_text: str,
) -> dict[str, Any]:
    """判断参数是否越界，并给出分类结果和置信度。"""
    current_value = to_number(current)
    bounds = parse_range(str(normal_range or ""))
    within = (
        current_value is not None
        and bounds is not None
        and bounds[0] <= current_value <= bounds[1]
    )
    abnormal = current_value is not None and bounds is not None and not within
    if not abnormal:
        return {
            "abnormal": False,
            "category": "",
            "confidence": 0.0,
            "needs_review": False,
            "symptom": symptom_text,
        }

    result = classify(symptom_text)
    category = result["category"]
    confidence = float(result["confidence"])
    if category == "未知":
        # 越界但症状无法归类时，不能当作已确认故障，交给人工研判。
        category = "参数异常"
        confidence = 0.0
    return {
        "abnormal": True,
        "category": category,
        "confidence": confidence,
        "needs_review": should_review(confidence),
        "symptom": symptom_text,
    }
