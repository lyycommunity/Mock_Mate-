"""路由：基础 / 系统配置 / 用户设置

由 main.py 拆分而来，函数体逻辑保持不变。
"""
import asyncio
import base64
import json
import logging
import os
import queue as queue_mod
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, UploadFile, File, Depends, Header, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel

import dashscope
from dashscope.audio.asr import Recognition, RecognitionCallback, RecognitionResult
from pypdf import PdfReader
from docx import Document

from ..config import HOST, PORT, DATA_DIR, ALLOW_SHARED_API_KEY, QWEN_API_KEY, DEV_MODE
from ..asr_phrases import get_or_create_vocabulary_id
from ..ai_client import AIClient
from ..settings_crypto import encrypt_key, decrypt_key, mask_key
from ..web_research import WebResearch
from ..interview_engine import InterviewEngine, QuestionPool, load_pool_cache, save_pool_cache
from ..tts import TTSEngine
from ..finetune import get_collector
from ..database import db
from ..mail import create_mailer, send_verification_email
from ..auth import (
    create_access_token, generate_code, save_code, verify_code,
    create_user, authenticate_user, get_user_by_id, email_exists,
    get_current_user, get_current_user_optional, decode_access_token, init_user_tables,
)
from ..mock_interview.interviewer_config import InterviewerConfig, InterviewerManager
from ..mock_interview.api_router import MockInterviewRouter
from ..mock_interview.api_models import (
    MockInterviewStartRequest,
    InterviewerCreateRequest, InterviewerUpdateRequest,
)
from .. import state as _state
from ..state import (
    ai, interviewer_manager, ROUND_TOTALS,
    _question_pools, _written_bg_tasks, _written_bg_results,
    AI_PROVIDERS, MODEL_CONFIG_KEYS,
    get_user_ai, get_user_ai_optional,
    load_owned_session, _background_written_batch, background_refill,
)
from ..schemas import (
    ConfigUpdate, SettingsUpdate, _mask_settings,
    SendCodeRequest, RegisterRequest, LoginRequest,
    ResearchRequest, ResumeText, ResumeScoreRequest,
    FeedbackRequest, FeedbackDataRequest,
    StartInterview, AnswerSubmission, EndInterview, HintRequest,
    FavoriteCreate, CustomQuestionCreate, CustomQuestionUpdate,
)

logger = logging.getLogger("mockmate")
router = APIRouter()

# ==================== 基础 ====================

@router.get("/api/status")
async def get_status(user_ai: AIClient = Depends(get_user_ai_optional)):
    from ..main import app  # 局部导入避免循环：诊断字段需统计主应用路由数
    stats = await db.cache_stats()
    return {
        "status": "ok",
        "provider": user_ai.provider,
        "mimo_ready": user_ai.mimo.ready,
        "deepseek_ready": user_ai.deepseek.ready,
        "qwen_ready": user_ai.qwen.ready,
        "zhipu_ready": user_ai.zhipu.ready,
        "db": "mysql" if db.available else "json",
        "cache": stats,
        # 诊断字段
        "_mock_routes": len([r for r in app.routes if 'mock' in getattr(r, 'path', '')]),
        "_total_routes": len(app.routes),
    }

@router.post("/api/config")
def update_config(cfg: ConfigUpdate, user_ai: AIClient = Depends(get_user_ai)):
    """切换 AI 提供商（API Key 由浏览器管理，不经过后端存储）"""
    if cfg.provider in ("mimo", "deepseek", "qwen", "zhipu"):
        user_ai.provider = cfg.provider
    return {"message": "配置已更新"}


# ==================== Prompt 模板管理（方案 D1）====================

class PromptVersionRequest(BaseModel):
    version: str


@router.get("/api/prompts/stats")
def get_prompt_stats(current_user: dict = Depends(get_current_user)):
    """查看模板版本、可用版本与 token 用量统计（需登录）。"""
    from ..prompt_store import prompt_store
    return prompt_store.stats()


@router.post("/api/prompts/version")
def set_prompt_version(req: PromptVersionRequest, current_user: dict = Depends(get_current_user)):
    """切换全局 Prompt 模板版本；不存在的版本会被拒绝并保持原值。"""
    from ..prompt_store import prompt_store
    before = prompt_store.version
    after = prompt_store.use_version(req.version)
    if after == before and req.version != after:
        raise HTTPException(400, f"Prompt 模板版本不存在: {req.version}")
    return {"version": after, "previous": before}


@router.get("/api/ai/resilience")
def get_ai_resilience(current_user: dict = Depends(get_current_user)):
    """查看 AI 熔断器状态与并发/频率/token 预算使用情况。"""
    from ..ai_resilience import ai_breakers, ai_budget
    return {"breakers": ai_breakers.snapshot(), "budget": ai_budget.snapshot()}


# ==================== 用户设置（服务端存储）====================

@router.get("/api/settings")
async def get_settings(current_user: dict = Depends(get_current_user)):
    """获取当前用户的 AI 设置（Key 只返回掩码）"""
    settings = await db.get_user_settings(current_user["id"])
    if not settings:
        return {
            "provider": "mimo",
            "keys": {p: None for p in AI_PROVIDERS},
            "configured": {p: False for p in AI_PROVIDERS},
            "models": {},
            "tts_enabled": True,
        }
    return _mask_settings(settings)


@router.put("/api/settings")
async def update_settings(req: SettingsUpdate, current_user: dict = Depends(get_current_user)):
    """部分更新用户设置：provider / keys / models / tts_enabled"""
    current = await db.get_user_settings(current_user["id"]) or {
        "provider": "mimo", "keys": {}, "models": {}, "tts_enabled": True,
    }

    if req.provider:
        if req.provider not in AI_PROVIDERS:
            raise HTTPException(400, f"无效的提供商: {req.provider}")
        current["provider"] = req.provider

    if req.keys is not None:
        keys = dict(current.get("keys", {}) or {})
        for provider, value in req.keys.items():
            if provider not in AI_PROVIDERS:
                continue
            value = (value or "").strip()
            keys[provider] = encrypt_key(value) if value else ""
        current["keys"] = keys

    if req.models is not None:
        models = dict(current.get("models", {}) or {})
        for key, value in req.models.items():
            if key not in MODEL_CONFIG_KEYS:
                continue
            value = (value or "").strip()
            if value:
                models[key] = value
            else:
                models.pop(key, None)
        current["models"] = models

    if req.tts_enabled is not None:
        current["tts_enabled"] = req.tts_enabled

    await db.save_user_settings(current_user["id"], current)
    saved = await db.get_user_settings(current_user["id"]) or current
    return _mask_settings(saved)


