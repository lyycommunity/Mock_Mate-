"""D1：Prompt 模板中心与引擎接入测试"""
import json

import pytest

from backend.prompt_store import PromptStore, estimate_tokens, prompt_store
from backend.mock_interview.interviewer_config import InterviewerConfig
from backend.mock_interview.mock_engine import MockInterviewEngine


def _make_repo(root, templates):
    for version, entries in templates.items():
        folder = root / version
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "prompts.json").write_text(
            json.dumps({"templates": entries}, ensure_ascii=False), encoding="utf-8"
        )
    return root


def test_load_render_and_token_stats(tmp_path):
    repo = _make_repo(tmp_path, {"v1": [{
        "name": "greet", "system": "你是{role}", "user": "问题：{question}",
    }]})
    store = PromptStore(repo, version="v1")
    messages = store.render_messages(
        "greet", [{"role": "user", "content": "fallback"}],
        role="面试官", question="介绍一下自己",
    )
    assert messages == [
        {"role": "system", "content": "你是面试官"},
        {"role": "user", "content": "问题：介绍一下自己"},
    ]
    stats = store.stats()
    assert stats["total_calls"] == 1
    assert stats["total_estimated_tokens"] > 0
    store.record_actual("greet", {"total_tokens": 42})
    assert store.stats()["total_actual_tokens"] == 42


def test_fallback_and_missing_placeholder(tmp_path):
    repo = _make_repo(tmp_path, {"v1": [{
        "name": "short", "user": "A={a} B={missing}",
    }]})
    store = PromptStore(repo)
    assert store.render("unknown", "原始文案") == "原始文案"
    assert store.render("short", "原始文案", a="1") == "A=1 B={missing}"


def test_version_fallback_and_switch(tmp_path):
    repo = _make_repo(tmp_path, {
        "v1": [{"name": "a", "user": "v1 文案"}, {"name": "b", "user": "公共文案"}],
        "v2": [{"name": "a", "user": "v2 文案"}],
    })
    store = PromptStore(repo, version="v2")
    assert store.get("a").version == "v2"
    assert store.get("b").version == "v1"  # 未定义的模板回退到 v1
    assert store.use_version("v3") == "v2"  # 不存在的版本不切换
    assert store.use_version("v1") == "v1"
    assert store.get("a").user == "v1 文案"


def test_db_loader_override(tmp_path):
    repo = _make_repo(tmp_path, {"v1": [{"name": "a", "user": "文件文案"}]})
    store = PromptStore(repo)
    store.set_db_loader(lambda name, version: {"user": "数据库文案"} if name == "a" else None)
    assert store.render("a", "fallback") == "文件文案"  # 文件优先
    assert store.render("missing", "fallback") == "fallback"
    store.set_db_loader(None)
    assert store.render("a", "fallback") == "文件文案"


def test_db_loader_when_file_absent(tmp_path):
    store = PromptStore(tmp_path)
    store.set_db_loader(lambda name, version: {"system": "DB", "user": "{value}"} if name == "x" else None)
    messages = store.render_messages("x", [{"role": "user", "content": "fallback"}], value="ok")
    assert messages[0]["content"] == "DB"
    assert messages[1]["content"] == "ok"


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("你好世界") > estimate_tokens("hi")


class _CaptureAI:
    def __init__(self):
        self.messages = None

    async def reason(self, messages, **kwargs):
        self.messages = messages
        return None


@pytest.mark.asyncio
async def test_mock_engine_uses_active_template():
    """切换 v2 后，拟真评分 prompt 使用 v2 文案；切回 v1 恢复。"""
    ai = _CaptureAI()
    engine = MockInterviewEngine(
        [InterviewerConfig(name="面试官", role="技术面试官", style="平和", focus_area=["基础"])],
        ai, resume="", profile={},
    )
    original = prompt_store.version
    try:
        assert prompt_store.use_version("v2") == "v2"
        await engine._evaluate_answer("我的回答")
        assert "资深、严格" in ai.messages[0]["content"]
        assert "评分锚点" in ai.messages[1]["content"]
        assert "我的回答" in ai.messages[1]["content"]
    finally:
        prompt_store.use_version(original)


def test_standard_engine_prompt_is_template_backed():
    from backend.interview_engine import InterviewEngine

    engine = InterviewEngine(_CaptureAI())
    text = engine._build_evaluation_prompt("问题", "回答", {"profile": {}})
    assert "你是一名资深面试官" in text
    assert "技术能力" not in text  # 通用模板，不含技术一面专属段落
