"""路由：标准面试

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

# ==================== 面试 ====================

@router.post("/api/interview/start")
async def start_interview(req: StartInterview, user_ai: AIClient = Depends(get_user_ai),
                          current_user: dict = Depends(get_current_user)):
    """开始一场新面试"""
    session_id = uuid.uuid4().hex[:12]
    profile = req.profile or {"position": req.position}
    engine = InterviewEngine(user_ai)
    tts = TTSEngine(user_ai)
    uid = current_user["id"]

    # 自定义题目模式
    if req.custom_question_ids:
        custom_questions = await db.list_custom_question_ids(req.custom_question_ids)
        if not custom_questions:
            raise HTTPException(400, "未找到指定的自定义题目")
        question = custom_questions[0]
        session = {
            "id": session_id,
            "position": req.position,
            "company": req.company,
            "resume": req.resume,
            "profile": profile,
            "round": "custom",
            "history": [],
            "current_question": question,
            "current_index": 0,
            "custom_questions": custom_questions,
            "created_at": datetime.now().isoformat(),
        }
        await db.save_session(session_id, session, user_id=uid)
        return {
            "session_id": session_id,
            "question": question,
            "question_index": 0,
            "round": "custom",
            "audio_url": None,
        }

    round_name = req.round

    # 笔试：先出 5 题秒开，答题时后台继续生成
    if round_name == "written":
        questions_initial = await engine.pre_generate_written(5, req.resume, profile)
        question = questions_initial[0]
        # 不再后台预生成，答题时池中余量不足会自动触发下一批
        session = {
            "id": session_id,
            "position": req.position,
            "company": req.company,
            "resume": req.resume,
            "profile": profile,
            "round": round_name,
            "history": [],
            "current_question": question,
            "current_index": 0,
            "written_questions": questions_initial,
            "written_total": 20,
            "created_at": datetime.now().isoformat(),
        }
        await db.save_session(session_id, session, user_id=uid)
        return {
            "session_id": session_id,
            "question": question,
            "question_index": 0,
            "round": round_name,
            "audio_url": None,
        }

    question = await engine.generate_first_question(req.resume, profile, round_name)
    enable_tts = req.enable_tts
    audio_path = await tts.synthesize(question["question"], session_id, 0) if enable_tts else None

    # 初始化题库池
    total_needed = ROUND_TOTALS.get(round_name, 8)
    pool = QuestionPool(total_needed=total_needed)
    cached = load_pool_cache(req.resume, req.position, round_name)
    if cached:
        pool.import_cached(cached)
        logger.info(f"题库缓存加载: {len(cached)} 题 (session={session_id})")
    _question_pools[session_id] = pool
    if pool.needs_refill():
        asyncio.create_task(background_refill(session_id, pool, req.resume, profile, round_name))

    session = {
        "id": session_id,
        "position": req.position,
        "company": req.company,
        "resume": req.resume,
        "profile": profile,
        "round": round_name,
        "history": [],
        "current_question": question,
        "current_index": 0,
        "enable_tts": enable_tts,
        "question_pool": pool.to_dict(),
        "created_at": datetime.now().isoformat(),
    }
    await db.save_session(session_id, session, user_id=uid)

    return {
        "session_id": session_id,
        "question": question,
        "question_index": 0,
        "round": round_name,
        "audio_url": f"/api/audio/{session_id}_q000.wav" if audio_path else None,
    }

@router.post("/api/interview/answer")
async def submit_answer(req: AnswerSubmission, user_ai: AIClient = Depends(get_user_ai),
                        current_user: dict = Depends(get_current_user)):
    """提交回答，获取评估和下一题"""
    session = await load_owned_session(req.session_id, current_user)
    uid = current_user["id"]

    # 实时更新 TTS 偏好（来自面试页面的即时开关）
    if req.enable_tts is not None:
        session["enable_tts"] = req.enable_tts

    current_q = session.get("current_question", {})
    question_text = current_q.get("question", "")
    engine = InterviewEngine(user_ai)
    tts = TTSEngine(user_ai)

    context = {"profile": session.get("profile", {}), "hint_used": req.hint_used}
    round_name = session.get("round", "tech_1")
    evaluation = await engine.evaluate_answer(question_text, req.answer, context, round_name, question_data=current_q)
    logger.info(f"提交回答: session={req.session_id}, q_index={req.question_index}, "
                f"score={evaluation.get('overall_score','?')}, "
                f"record_id={evaluation.get('_record_id','none')}")

    session["history"].append({
        "q": question_text,
        "a": req.answer,
        "score": evaluation,
        "type": current_q.get("type", ""),
        "topic": current_q.get("topic", ""),
    })

    # 自定义题目模式：从预加载列表取下一题，不 AI 生成
    custom_qs = session.get("custom_questions", [])
    if custom_qs:
        next_index = session["current_index"] + 1
        if next_index < len(custom_qs):
            next_q = custom_qs[next_index]
        else:
            next_q = None
        session["current_question"] = next_q
        session["current_index"] = next_index
        await db.save_session(req.session_id, session, user_id=uid)
        return {
            "evaluation": evaluation,
            "next_question": next_q,
            "next_index": next_index,
            "audio_url": None,
        }

    # 笔试预生成模式：从池取题 + 后台补充
    written_qs = session.get("written_questions", [])
    written_total = session.get("written_total", 0)
    if round_name == "written" and written_qs:
        next_index = session["current_index"] + 1

        # 合并后台已完成的生成结果
        bg_qs = _written_bg_results.pop(req.session_id, None)
        if bg_qs:
            written_qs.extend(bg_qs)
            session["written_questions"] = written_qs

        # 从池取下一题
        if next_index < len(written_qs):
            next_q = written_qs[next_index]
        elif next_index < written_total:
            # 等后台任务（最多 5s），超时则 on-the-fly 生成 1 题
            task = _written_bg_tasks.get(req.session_id)
            if task and not task.done():
                try:
                    await asyncio.wait_for(task, timeout=5)
                except asyncio.TimeoutError:
                    pass
            bg_qs = _written_bg_results.pop(req.session_id, []) or []
            if bg_qs:
                written_qs.extend(bg_qs)
                session["written_questions"] = written_qs
            if next_index < len(written_qs):
                next_q = written_qs[next_index]
            else:
                # 后台没赶上，即时生成 1 题
                next_q = await engine.generate_next_question(
                    session["history"], session.get("resume", ""), session.get("profile", {}),
                    round_name="written",
                )
        else:
            next_q = None

        # 池中余量不足时触发下一批后台生成
        remaining = len(written_qs) - next_index
        if remaining <= 4 and len(written_qs) < written_total \
           and req.session_id not in _written_bg_tasks:
            batch_count = min(5, written_total - len(written_qs))
            used = {h["q"] for h in session.get("history", [])} | {q["question"] for q in written_qs}
            task = asyncio.create_task(
                _background_written_batch(req.session_id, batch_count,
                                          session.get("resume", ""), session.get("profile", {}),
                                          used)
            )
            _written_bg_tasks[req.session_id] = task

        session["current_question"] = next_q
        session["current_index"] = next_index
        await db.save_session(req.session_id, session, user_id=uid)
        return {
            "evaluation": evaluation,
            "next_question": next_q,
            "next_index": next_index,
            "audio_url": None,
        }

    next_index = session["current_index"] + 1

    # 从题库池取题（按难度匹配）
    pool = _question_pools.get(req.session_id)
    if pool is None:
        pool_dict = session.get("question_pool")
        if pool_dict:
            pool = QuestionPool.from_dict(pool_dict)
            _question_pools[req.session_id] = pool

    if pool:
        last_score = evaluation.get("overall_score", 5)
        if last_score >= 7:
            next_diff = "hard"
        elif last_score >= 4:
            next_diff = "medium"
        else:
            next_diff = "easy"

        next_q = pool.pop(next_diff)
        if next_q is None:
            # 目标难度无题，降级取其他难度
            for diff in ["medium", "easy", "hard"]:
                if diff != next_diff:
                    next_q = pool.pop(diff)
                    if next_q:
                        break
        logger.info(f"从题库取题: diff={next_diff}, result={'命中' if next_q else '未命中'} "
                    f"(池中: easy={len(pool.easy)} medium={len(pool.medium)} hard={len(pool.hard)})")

        # 触发后台补题
        if pool.needs_refill() and not pool.is_saturated():
            asyncio.create_task(background_refill(
                req.session_id, pool, session.get("resume", ""),
                session.get("profile", {}), session.get("round", "tech_1"),
            ))
    else:
        next_q = None

    if next_q is None:
        next_q = await engine.generate_next_question(
            session["history"], session.get("resume", ""), session.get("profile", {}),
            round_name=session.get("round", "tech_1"),
        )

    audio_path = await tts.synthesize(next_q["question"], req.session_id, next_index) \
        if session.get("enable_tts", True) else None

    session["current_question"] = next_q
    session["current_index"] = next_index
    if pool:
        session["question_pool"] = pool.to_dict()
    await db.save_session(req.session_id, session, user_id=uid)

    return {
        "evaluation": evaluation,
        "next_question": next_q,
        "next_index": next_index,
        "audio_url": f"/api/audio/{req.session_id}_q{next_index:03d}.wav" if audio_path else None,
    }

@router.post("/api/interview/end")
async def end_interview(req: EndInterview, user_ai: AIClient = Depends(get_user_ai),
                        current_user: dict = Depends(get_current_user)):
    """结束面试，生成报告"""
    session = await load_owned_session(req.session_id, current_user)

    engine = InterviewEngine(user_ai)
    report = await engine.end_interview(session["history"], session.get("profile", {}),
                                        round_name=session.get("round", "tech_1"))
    session["report"] = report

    # 缓存盈余题目到复用池
    pool = _question_pools.pop(req.session_id, None)
    if pool is None:
        pool_dict = session.get("question_pool")
        if pool_dict:
            pool = QuestionPool.from_dict(pool_dict)
    if pool:
        surplus = pool.surplus()
        if surplus:
            save_pool_cache(session.get("resume", ""), session.get("position", ""),
                           session.get("round", ""), surplus)
            logger.info(f"缓存盈余: {len(surplus)} 题 (session={req.session_id})")

    await db.save_session(req.session_id, session, user_id=current_user["id"])

    return {"report": report, "history": session["history"], "round": session.get("round", "")}

@router.post("/api/interview/hint")
async def get_hint(req: HintRequest, user_ai: AIClient = Depends(get_user_ai),
                   current_user: dict = Depends(get_current_user)):
    """获取面试题提示"""
    session = await load_owned_session(req.session_id, current_user)
    current_q = session.get("current_question", {})
    question_text = current_q.get("question", "")
    question_type = current_q.get("type", "")
    question_topic = current_q.get("topic", "")

    engine = InterviewEngine(user_ai)
    hint = await engine.generate_hint(question_text, question_type, question_topic)
    return {"hint": hint}

