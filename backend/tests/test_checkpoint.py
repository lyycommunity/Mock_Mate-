"""D3：拟真面试断点续面与多维报告测试"""
import pytest

from backend.mock_interview.api_router import MockInterviewRouter
from backend.mock_interview.interviewer_config import InterviewerConfig
from backend.mock_interview.mock_engine import MockInterviewEngine
from backend.mock_interview.mock_state import record_answer, record_question


class FakeAI:
    ready = True

    async def reason(self, messages, **kwargs):
        return None

    async def stream_reason(self, messages, **kwargs):
        return
        yield  # pragma: no cover


def _configs():
    return [
        InterviewerConfig(name="技术面试官", role="高级工程师", style="平和", focus_area=["技术"]),
        InterviewerConfig(name="HR", role="HR 负责人", style="温和", focus_area=["动机"]),
    ]


@pytest.mark.asyncio
async def test_checkpoint_roundtrip_and_owner_guard():
    router = MockInterviewRouter(FakeAI())
    result = await router.create_session(
        _configs(), "我的简历", {"position": "后端工程师"}, user_id="u1",
    )
    sid = result["session_id"]
    engine = router.get_session(sid)
    engine.state = record_question(engine.state, "第一题？", "技术面试官")
    engine.state = record_answer(engine.state, "我的回答", 88, "不错")
    await router.save_checkpoint(sid)

    # 模拟服务重启：内存会话丢失，仅保留磁盘断点
    router.sessions.clear()
    router.session_owners.clear()
    data = router.load_checkpoint(sid, "u1")
    assert data["state"]["history"][-1]["score"] == 88
    assert len(router.list_checkpoints("u1")) == 1
    assert router.list_checkpoints("other") == []
    with pytest.raises(PermissionError):
        router.load_checkpoint(sid, "u2")

    restored = await router.resume_checkpoint(sid, "u1")
    assert restored["session_id"] == sid
    assert router.get_session(sid).state["history"][-1]["answer"] == "我的回答"
    assert router.session_owners[sid] == "u1"

    router.delete_checkpoint(sid)
    assert router.load_checkpoint(sid, "u1") is None


@pytest.mark.asyncio
async def test_resume_missing_checkpoint_raises():
    router = MockInterviewRouter(FakeAI())
    with pytest.raises(ValueError):
        await router.resume_checkpoint("not-exist", "u1")


def test_multi_dimension_report():
    engine = MockInterviewEngine(_configs(), FakeAI(), "简历", {})
    state = record_question(engine.state, "技术问题？", "技术面试官")
    state = record_answer(state, "回答一", 80, "good")
    state = record_question(state, "动机问题？", "HR")
    state = record_answer(state, "回答二", 60, "ok")
    engine.state = state

    dimensions = engine.build_multi_dimension_report()
    assert {item["name"]: item["avg"] for item in dimensions["by_interviewer"]} == {
        "技术面试官": 80.0, "HR": 60.0,
    }
    assert [item["score"] for item in dimensions["trend"]] == [80, 60]
    assert dimensions["coverage"]["total"] >= 0
