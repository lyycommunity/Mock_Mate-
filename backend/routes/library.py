"""路由：收藏 / 自定义题库 / 会话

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

# ==================== 题目收藏 ====================

@router.post("/api/favorites")
async def create_favorite(req: FavoriteCreate, current_user: dict = Depends(get_current_user)):
    """收藏题目"""
    fav_id = await db.save_favorite(req.model_dump(), user_id=current_user["id"])
    return {"id": fav_id, "message": "已收藏"}

@router.get("/api/favorites")
async def list_favorites(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
    search: str = Query(""),
    current_user: dict = Depends(get_current_user),
):
    """获取当前用户的收藏题目（支持分页和搜索）"""
    return await db.list_favorites(user_id=current_user["id"], page=page, page_size=page_size, search=search)

@router.delete("/api/favorites/{fav_id}")
async def delete_favorite(fav_id: int, current_user: dict = Depends(get_current_user)):
    """删除收藏题目"""
    if not await db.delete_favorite(fav_id, user_id=current_user["id"]):
        raise HTTPException(404, "收藏不存在")
    return {"message": "已取消收藏"}

# ==================== 自定义题目 ====================

@router.post("/api/custom/questions")
async def create_custom_question(req: CustomQuestionCreate, current_user: dict = Depends(get_current_user)):
    """创建自定义题目"""
    qid = await db.create_custom_question(req.model_dump(), user_id=current_user["id"])
    return {"id": qid, "message": "题目已创建"}

@router.get("/api/custom/questions")
async def list_custom_questions(current_user: dict = Depends(get_current_user)):
    """获取当前用户的自定义题目"""
    return {"questions": await db.list_custom_questions(user_id=current_user["id"])}

@router.get("/api/custom/questions/{qid}")
async def get_custom_question(qid: int, current_user: dict = Depends(get_current_user)):
    """获取单个自定义题目（仅当前用户）"""
    q = await db.get_custom_question(qid, user_id=current_user["id"])
    if not q:
        raise HTTPException(404, "题目不存在")
    return q

@router.put("/api/custom/questions/{qid}")
async def update_custom_question(qid: int, req: CustomQuestionUpdate, current_user: dict = Depends(get_current_user)):
    """更新自定义题目"""
    if not await db.update_custom_question(qid, req.model_dump(), user_id=current_user["id"]):
        raise HTTPException(404, "题目不存在")
    return {"message": "题目已更新"}

@router.delete("/api/custom/questions/{qid}")
async def delete_custom_question(qid: int, current_user: dict = Depends(get_current_user)):
    """删除自定义题目"""
    if not await db.delete_custom_question(qid, user_id=current_user["id"]):
        raise HTTPException(404, "题目不存在")
    return {"message": "题目已删除"}

@router.get("/api/interview/session/{session_id}")
async def get_session(session_id: str, current_user: dict = Depends(get_current_user)):
    """获取面试会话详情（仅会话所有者）"""
    session = await load_owned_session(session_id, current_user)
    # 剥离内部字段避免泄漏到前端
    cq = session.get("current_question")
    if isinstance(cq, dict):
        cq = {k: v for k, v in cq.items() if not k.startswith("__")}
    return {
        "id": session["id"],
        "type": "mock" if (session.get("round") or "") == "mock" else "normal",
        "position": session.get("position"),
        "company": session.get("company"),
        "date": session.get("created_at", ""),
        "round": session.get("round", ""),
        "history": session.get("history", []),
        "report": session.get("report"),
        "current_question": cq,
        "current_index": session.get("current_index", 0),
        "custom_questions": session.get("custom_questions", []),
    }


