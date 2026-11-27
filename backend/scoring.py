"""统一评分量纲与抽象（方案 C2）。

背景
----
项目存在两套面试引擎，评分量纲不一致：

* 标准面试引擎（interview_engine.py）：10 分制，单题 ``overall_score`` 与
  报告 ``overall_score`` 都是 0-10；维度 ``score_breakdown`` 也是 0-10。
* 拟真面试引擎（mock_interview/mock_engine.py）：100 分制，单题 ``score``
  与报告 ``overall_score`` 都是 0-100；且没有能力维度字段。

更麻烦的是两者报告里都有同名字段 ``overall_score``，量纲却不同，
历史列表（database.py）与前端图表若混用会得出错误结论。

设计原则（兼容优先）
--------------------
**不修改任何原有字段的取值**，只向评分结果 dict "追加"标准化字段：

* ``score_100``    ——统一到 0-100 量纲的分数（跨引擎可比）
* ``score_10``     ——统一到 0-10 量纲的分数
* ``score_scale``  ——原始量纲标记（"0-10" / "0-100"）
* ``score_breakdown_100`` ——（可选）统一到 0-100 的能力维度

这样：旧前端读 ``overall_score`` / ``score`` 的行为完全不变；新代码可选用
标准字段做跨引擎对比、统一绘图与颜色阈值。

本模块只做纯函数，无外部依赖，便于单测。
"""
from typing import Optional

SCALE_10 = "0-10"
SCALE_100 = "0-100"

# 标准能力维度（两引擎交集的语义锚点）
STANDARD_DIMENSIONS = ("technical", "logic", "depth", "communication")


def _as_number(value) -> Optional[float]:
    """把可能是 str/None 的分数安全转成 float，失败返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except (ValueError, AttributeError):
            return None
    return None


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    """把分数约束在 [low, high] 区间。"""
    return max(low, min(high, value))


def to_100(value, source_scale: str = SCALE_10) -> Optional[float]:
    """把任意量纲的分数转成 0-100（并 clamp）。

    ``source_scale`` 传 ``SCALE_10`` 时按 10 分制放大 10 倍；
    传 ``SCALE_100`` 时原样保留。无法解析的值返回 None。
    """
    num = _as_number(value)
    if num is None:
        return None
    if source_scale == SCALE_10:
        num = num * 10
    return round(clamp(num, 0.0, 100.0), 1)


def to_10(value, source_scale: str = SCALE_100) -> Optional[float]:
    """把任意量纲的分数转成 0-10（并 clamp）。"""
    num = _as_number(value)
    if num is None:
        return None
    if source_scale == SCALE_100:
        num = num / 10
    return round(clamp(num, 0.0, 10.0), 1)


def normalize(value, source_scale: str) -> dict:
    """返回某分数在两种量纲下的表示。"""
    return {
        "score_100": to_100(value, source_scale),
        "score_10": to_10(value, source_scale),
        "score_scale": source_scale,
    }


def attach_standard(
    payload: dict,
    source_scale: str,
    *,
    key: str = "overall_score",
    breakdown: Optional[dict] = None,
) -> dict:
    """原地给评分 dict 追加标准分数字段，返回同一个 dict。

    Parameters
    ----------
    payload : dict
        评分结果（单题评估或报告）。原有字段一律不动。
    source_scale : str
        ``payload[key]`` 的原始量纲（SCALE_10 / SCALE_100）。
    key : str
        作为综合分来源的字段名。标准引擎用 ``overall_score``，
        拟真引擎用 ``score``。
    breakdown : dict, optional
        能力维度 dict（如 ``score_breakdown``），会额外追加
        ``score_breakdown_100``。
    """
    if not isinstance(payload, dict):
        return payload
    raw = payload.get(key)
    payload.update(normalize(raw, source_scale))
    if isinstance(breakdown, dict):
        payload["score_breakdown_100"] = standardize_breakdown(breakdown, source_scale)
    return payload


def standardize_breakdown(breakdown: dict, source_scale: str) -> dict:
    """把能力维度 dict 统一到 0-100 量纲，未知维度原样保留键名。"""
    out = {}
    for dim, value in (breakdown or {}).items():
        if isinstance(value, (int, float, str)) and not isinstance(value, bool):
            out[dim] = to_100(value, source_scale)
        else:
            out[dim] = value
    return out


def summarize(scores, source_scale: str = SCALE_100) -> dict:
    """对一组分数求均值，返回统一量纲汇总。

    用于替代两套引擎各自手写的 ``sum/len`` 平均逻辑。
    """
    values = [to_100(s, source_scale) for s in (scores or [])]
    values = [v for v in values if v is not None]
    if not values:
        return {"avg_100": None, "avg_10": None, "count": 0}
    avg100 = round(sum(values) / len(values), 1)
    return {
        "avg_100": avg100,
        "avg_10": round(avg100 / 10, 1),
        "count": len(values),
    }
