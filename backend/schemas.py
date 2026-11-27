"""MockMate 请求数据模型（Pydantic）。

从 main.py 抽离，集中管理所有 API 请求体结构与设置脱敏视图。
"""
from typing import Optional
from pydantic import BaseModel

from .state import AI_PROVIDERS
from .settings_crypto import mask_key, decrypt_key

# ---------- Request Models ----------

class ConfigUpdate(BaseModel):
    provider: str = ""


class SettingsUpdate(BaseModel):
    provider: Optional[str] = None
    keys: Optional[dict] = None      # {"mimo": "新key" | ""}，空串表示清除
    models: Optional[dict] = None    # {"qwen_reasoner_model": "..." | ""}
    tts_enabled: Optional[bool] = None


def _mask_settings(settings: dict) -> dict:
    """将存储的用户设置转为对外安全视图（Key 只给掩码）"""
    keys = settings.get("keys", {}) or {}
    keys_masked = {}
    configured = {}
    for p in AI_PROVIDERS:
        raw = keys.get(p, "")
        keys_masked[p] = mask_key(decrypt_key(raw)) if raw else None
        configured[p] = bool(raw)
    models = {k: v for k, v in (settings.get("models", {}) or {}).items() if v}
    return {
        "provider": settings.get("provider") or "mimo",
        "keys": keys_masked,
        "configured": configured,
        "models": models,
        "tts_enabled": bool(settings.get("tts_enabled", True)),
    }


# ---------- Auth Request Models ----------

class SendCodeRequest(BaseModel):
    email: str

class RegisterRequest(BaseModel):
    email: str
    password: str
    code: str
    nickname: str = ""

class LoginRequest(BaseModel):
    email: str
    password: str

class ResearchRequest(BaseModel):
    position: str
    company: str = ""
    refresh: bool = False

class ResumeText(BaseModel):
    text: str

class ResumeScoreRequest(BaseModel):
    resume: str
    profile: dict

class FeedbackRequest(BaseModel):
    """点赞/点踩反馈"""
    record_type: str = "eval"    # "eval" | "score"
    record_id: str               # collector 返回的 ID
    rating: str                  # "up" | "down"
    corrections: Optional[dict] = None  # 点踩后的修正值

class FeedbackDataRequest(BaseModel):
    """获取训练数据列表"""
    record_type: Optional[str] = None
    quality: Optional[str] = None
    source: str = "raw"

class StartInterview(BaseModel):
    resume: str
    position: str
    company: str = ""
    profile: dict = {}
    round: str = "tech_1"
    custom_question_ids: list[int] = []
    enable_tts: bool = True

class AnswerSubmission(BaseModel):
    session_id: str
    question_index: int
    answer: str
    hint_used: bool = False
    enable_tts: Optional[bool] = None

class EndInterview(BaseModel):
    session_id: str

class HintRequest(BaseModel):
    session_id: str
    question_index: int

class FavoriteCreate(BaseModel):
    session_id: str = ""
    question: str
    type: str = ""
    difficulty: str = ""
    topic: str = ""
    user_answer: str = ""
    overall_score: int = 0

class CustomQuestionCreate(BaseModel):
    question: str
    type: str = "技术"
    difficulty: str = "medium"
    topic: str = ""
    expected_points: list = []
    tags: str = ""

class CustomQuestionUpdate(BaseModel):
    question: str
    type: str = "技术"
    difficulty: str = "medium"
    topic: str = ""
    expected_points: list = []
    tags: str = ""
