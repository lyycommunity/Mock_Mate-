"""路由：历史记录 / 微调数据反馈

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

# ==================== 历史记录 ====================

@router.get("/api/history")
async def list_history(current_user: dict = Depends(get_current_user)):
    """获取当前用户的历史面试记录"""
    return {"sessions": await db.list_sessions(user_id=current_user["id"])}

@router.delete("/api/history/{session_id}")
async def delete_history(session_id: str, current_user: dict = Depends(get_current_user)):
    """删除面试记录"""
    if await db.delete_session(session_id, user_id=current_user["id"]):
        return {"message": "已删除"}
    raise HTTPException(404, "记录不存在")


# ==================== 微调数据反馈 ====================

@router.post("/api/feedback/submit")
async def submit_feedback(req: FeedbackRequest, current_user: dict = Depends(get_current_user)):
    """提交点赞/点踩反馈"""
    collector = get_collector()
    ok = collector.submit_feedback(req.record_type, req.record_id, req.rating, req.corrections)
    if not ok:
        raise HTTPException(404, "反馈目标不存在")
    return {"message": "反馈已记录"}

@router.post("/api/training/data")
async def list_training_data(req: FeedbackDataRequest, current_user: dict = Depends(get_current_user)):
    """获取训练数据列表"""
    collector = get_collector()
    records = collector.list_records(req.record_type, req.quality, req.source)
    return {"records": records}

@router.get("/api/training/stats")
async def training_stats(current_user: dict = Depends(get_current_user)):
    """获取训练数据统计"""
    collector = get_collector()
    return collector.get_stats()


