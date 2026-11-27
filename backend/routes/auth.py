"""路由：用户认证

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

# ==================== 用户认证 ====================

@router.post("/api/auth/send-code")
async def send_verification_code(req: SendCodeRequest):
    """发送邮箱验证码（基于 fastapi-mail 异步发送）"""
    email = req.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(400, "请输入有效邮箱地址")
    # 生成验证码
    code = generate_code()
    save_code(email, code)
    # 异步发送邮件（验证码绝不写入日志）
    sent = await send_verification_email(_state.mailer, email, code)
    logger.info("验证码已发送到 %s（sent=%s）", email, bool(sent))
    resp = {"message": "验证码已发送"}
    # 仅显式开发模式且邮件未发出时回显验证码，生产环境永不存在该字段
    if DEV_MODE and not sent:
        resp["dev_code"] = code
    return resp


@router.post("/api/auth/register")
async def register(req: RegisterRequest):
    """用户注册（邮箱 + 验证码）"""
    email = req.email.strip().lower()
    if not email or "@" not in email:
        raise HTTPException(400, "请输入有效邮箱")
    if len(req.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    # 校验验证码
    if not verify_code(email, req.code):
        raise HTTPException(400, "验证码错误或已过期")
    # 检查邮箱是否已注册
    if db.available and db.pool:
        if await email_exists(db.pool, email):
            raise HTTPException(409, "该邮箱已被注册")
        user_id = await create_user(db.pool, email, req.password, req.nickname)
        if user_id is None:
            raise HTTPException(409, "该邮箱已被注册")
    else:
        # MySQL 不可用时模拟注册（仅开发）
        logger.warning(f"[DEV] 模拟注册: {email}")
        user_id = 1
    # 生成 Token
    token = create_access_token(user_id, email)
    return {
        "token": token,
        "user": {"id": user_id, "email": email, "nickname": req.nickname or email.split("@")[0]},
    }


@router.post("/api/auth/login")
async def login(req: LoginRequest):
    """用户登录"""
    email = req.email.strip().lower()
    if not email or not req.password:
        raise HTTPException(400, "请输入邮箱和密码")
    if not db.available or not db.pool:
        raise HTTPException(503, "数据库不可用，无法登录")
    user = await authenticate_user(db.pool, email, req.password)
    if not user:
        raise HTTPException(401, "邮箱或密码错误")
    token = create_access_token(user["id"], user["email"])
    return {
        "token": token,
        "user": {"id": user["id"], "email": user["email"], "nickname": user.get("nickname", "")},
    }


@router.get("/api/auth/me")
async def get_me(current_user: dict = Depends(get_current_user)):
    """获取当前登录用户信息"""
    if db.available and db.pool:
        user = await get_user_by_id(db.pool, current_user["id"])
        if user:
            return {"id": user["id"], "email": user["email"], "nickname": user.get("nickname", "")}
    return current_user


