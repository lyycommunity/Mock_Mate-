"""路由：音频 / 语音测试接口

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

# ==================== 语音 ====================

@router.get("/api/audio/{filename}")
async def get_audio(filename: str):
    # 仅允许纯文件名（拒绝 ../ 与路径分隔符/反斜杠），防路径穿越
    import re as _re
    safe_name = Path(filename).name
    if safe_name != filename or not _re.fullmatch(r"[A-Za-z0-9_\-.]+", safe_name):
        raise HTTPException(400, "非法文件名")
    audio_path = (DATA_DIR / "audios" / safe_name).resolve()
    audios_root = (DATA_DIR / "audios").resolve()
    if not str(audio_path).startswith(str(audios_root) + os.sep):
        raise HTTPException(400, "非法文件名")
    if not audio_path.exists():
        raise HTTPException(404, "音频不存在")
    return FileResponse(str(audio_path), media_type="audio/wav", filename=safe_name)


# ==================== 语音测试 ====================

@router.get("/api/mock/voice/tts")
async def voice_test_tts(voice: str = Query(default="默认", description="音色：稳重男声/温柔女声/知性女声/阳光男声/活泼女声"),
                         user_ai: AIClient = Depends(get_user_ai),
                         current_user: dict = Depends(get_current_user)):
    """测试语音合成：生成测试音频并返回 URL（使用登录用户的 Key）"""
    test_text = "欢迎使用 MockMate，语音合成功能测试正常。"
    filename = f"tts_test_{uuid.uuid4().hex[:8]}.wav"
    filepath = DATA_DIR / "audios" / filename
    audio_data = await user_ai.text_to_speech(test_text, voice=voice)
    if audio_data is None:
        raise HTTPException(503, "语音合成服务不可用，请检查 API 配置")
    filepath.write_bytes(audio_data)
    return {"status": "ok", "message": "语音合成正常", "audio_url": f"/api/audio/{filename}", "voice": voice}


@router.post("/api/mock/voice/asr")
async def voice_test_asr(file: UploadFile = File(...),
                         user_ai: AIClient = Depends(get_user_ai),
                         current_user: dict = Depends(get_current_user)):
    """测试语音识别：上传音频，返回转写文字（使用登录用户的 Key）"""
    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(400, "音频文件为空")
    text = await user_ai.speech_to_text(audio_bytes)
    if text is None:
        raise HTTPException(503, "语音识别服务不可用，请检查 API 配置")
    return {"status": "ok", "transcription": text}


