"""方案 C2：统一评分量纲模块的单元测试。"""
import pytest

from backend.scoring import (
    SCALE_10, SCALE_100,
    to_100, to_10, clamp, normalize,
    attach_standard, standardize_breakdown, summarize,
)


class TestConversions:
    def test_to_100_from_10_scale(self):
        assert to_100(8.5, SCALE_10) == 85.0
        assert to_100(10, SCALE_10) == 100.0
        assert to_100(0, SCALE_10) == 0.0

    def test_to_100_from_100_scale_clamps(self):
        assert to_100(75, SCALE_100) == 75.0
        assert to_100(150, SCALE_100) == 100.0
        assert to_100(-5, SCALE_100) == 0.0

    def test_to_10(self):
        assert to_10(85, SCALE_100) == 8.5
        assert to_10(8, SCALE_10) == 8.0
        assert to_10(100, SCALE_100) == 10.0

    def test_invalid_values(self):
        assert to_100(None, SCALE_10) is None
        assert to_100("abc", SCALE_10) is None
        assert to_100(True, SCALE_10) is None
        assert to_100("7.5", SCALE_10) == 75.0

    def test_clamp(self):
        assert clamp(50) == 50
        assert clamp(200) == 100
        assert clamp(-1) == 0

    def test_normalize(self):
        n = normalize(7, SCALE_10)
        assert n == {"score_100": 70.0, "score_10": 7.0, "score_scale": SCALE_10}


class TestAttachStandard:
    def test_standard_engine_10_scale(self):
        payload = {"overall_score": 8, "summary": "不错"}
        out = attach_standard(payload, SCALE_10, key="overall_score")
        assert out is payload  # 原地修改
        assert payload["overall_score"] == 8  # 原字段不变
        assert payload["score_100"] == 80.0
        assert payload["score_10"] == 8.0
        assert payload["score_scale"] == SCALE_10

    def test_mock_engine_100_scale(self):
        payload = {"score": 85, "evaluation": "good"}
        out = attach_standard(payload, SCALE_100, key="score")
        assert out["score"] == 85
        assert out["score_100"] == 85.0
        assert out["score_10"] == 8.5

    def test_with_breakdown(self):
        payload = {"overall_score": 8, "score_breakdown": {"technical": 9, "logic": 7}}
        attach_standard(payload, SCALE_10, breakdown=payload["score_breakdown"])
        assert payload["score_breakdown_100"] == {"technical": 90.0, "logic": 70.0}

    def test_none_score_is_safe(self):
        payload = {"overall_score": None}
        attach_standard(payload, SCALE_10)
        assert payload["score_100"] is None
        assert payload["score_10"] is None

    def test_non_dict_passthrough(self):
        assert attach_standard("not a dict", SCALE_10) == "not a dict"


class TestBreakdownAndSummary:
    def test_standardize_breakdown(self):
        assert standardize_breakdown({"technical": 8, "logic": 6}, SCALE_10) == {
            "technical": 80.0, "logic": 60.0
        }

    def test_summarize(self):
        s = summarize([80, 90, 70], SCALE_100)
        assert s == {"avg_100": 80.0, "avg_10": 8.0, "count": 3}

    def test_summarize_10_scale(self):
        s = summarize([8, 9], SCALE_10)
        assert s["avg_100"] == 85.0
        assert s["avg_10"] == 8.5

    def test_summarize_empty(self):
        assert summarize([], SCALE_100) == {"avg_100": None, "avg_10": None, "count": 0}
        assert summarize([None, "x"], SCALE_100)["count"] == 0
