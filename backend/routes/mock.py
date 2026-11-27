"""路由：拟真面试（多面试官 + WebSocket）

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

# ==================== 拟真面试（多面试官）====================

# ----- 面试官角色 CRUD -----

@router.post("/api/mock/interviewers", dependencies=[Depends(get_current_user)])
async def create_interviewer(req: InterviewerCreateRequest):
    """创建面试官角色"""
    config = interviewer_manager.add_interviewer(
        name=req.name,
        role=req.role,
        style=req.style,
        focus_area=req.focus_area,
        prompt_template=req.prompt_template,
        voice_style=req.voice_style,
        aggressiveness=req.aggressiveness,
        follow_up_depth=req.follow_up_depth,
        interruption_rate=req.interruption_rate,
        preferred_stages=req.preferred_stages,
    )
    return {"interviewer": config.to_dict()}


@router.get("/api/mock/interviewers", dependencies=[Depends(get_current_user)])
async def list_interviewers():
    """列出所有面试官角色"""
    return {"interviewers": [iv.to_dict() for iv in interviewer_manager.list_interviewers()]}


@router.get("/api/mock/interviewers/{interviewer_id}", dependencies=[Depends(get_current_user)])
async def get_interviewer(interviewer_id: str):
    """获取单个面试官角色"""
    config = interviewer_manager.get_interviewer(interviewer_id)
    if not config:
        raise HTTPException(404, "面试官不存在")
    return {"interviewer": config.to_dict()}


@router.put("/api/mock/interviewers/{interviewer_id}", dependencies=[Depends(get_current_user)])
async def update_interviewer(interviewer_id: str, req: InterviewerUpdateRequest):
    """更新面试官角色"""
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    config = interviewer_manager.update_interviewer(interviewer_id, **updates)
    if not config:
        raise HTTPException(404, "面试官不存在")
    return {"interviewer": config.to_dict()}


@router.delete("/api/mock/interviewers/{interviewer_id}", dependencies=[Depends(get_current_user)])
async def delete_interviewer(interviewer_id: str):
    """删除面试官角色"""
    ok = interviewer_manager.remove_interviewer(interviewer_id)
    if not ok:
        raise HTTPException(404, "面试官不存在")
    return {"message": "面试官已删除"}


# ----- 拟真面试会话 -----

async def _persist_mock_report(session_id: str, result: dict) -> None:
    """将拟真面试报告（含问答历史与评分）持久化到数据库"""
    try:
        session = await db.load_session(session_id)
        if session:
            session["status"] = "completed"
            session["report"] = result
            if result.get("history"):
                session["history"] = result["history"]
            await db.save_session(session_id, session)
    except Exception as e:
        logger.warning(f"保存拟真面试报告失败: {e}")


@router.post("/api/mock/interview/start")
async def mock_interview_start(req: MockInterviewStartRequest,
                                user_ai: AIClient = Depends(get_user_ai),
                                current_user: dict = Depends(get_current_user)):
    """启动拟真面试"""
    router = _state.mock_interview_router

    # 获取面试官配置
    configs = []
    for iv_id in req.interviewer_ids:
        config = interviewer_manager.get_interviewer(iv_id)
        if not config:
            raise HTTPException(404, f"面试官不存在: {iv_id}")
        configs.append(config)

    # 获取简历和岗位画像（优先使用前端传入的，否则从数据库获取）
    resume = req.resume or ""
    profile = req.profile or {}
    if not resume:
        try:
            sessions = await db.list_sessions(user_id=current_user["id"])
            if sessions:
                resume = sessions[0].get("resume", "")
                profile = sessions[0].get("profile", {})
        except Exception:
            pass

    result = await router.create_session(
        interviewer_configs=configs,
        resume=resume,
        profile=profile,
        max_duration=req.max_duration,
        wrap_up_threshold=req.wrap_up_threshold,
        user_id=current_user["id"],
    )

    # 持久化到数据库
    try:
        pos = (req.profile or {}).get("position", "") or (req.resume or "")[:30] or "拟真面试"
        co = (req.profile or {}).get("company", "") or ""
        mock_session = {
            "id": result["session_id"],
            "type": "mock",
            "position": pos,
            "company": co,
            "round": "mock",
            "interviewer_ids": req.interviewer_ids,
            "status": "active",
            "user_id": current_user["id"],
            "created_at": datetime.now().isoformat(),
        }
        await db.save_session(result["session_id"], mock_session, user_id=current_user["id"])
    except Exception as e:
        logger.warning(f"保存拟真面试会话失败: {e}")

    return result


@router.post("/api/mock/interview/end/{session_id}")
async def mock_interview_end(session_id: str,
                              user_ai: AIClient = Depends(get_user_ai),
                              current_user: dict = Depends(get_current_user)):
    """结束拟真面试"""
    router = _state.mock_interview_router

    try:
        router.assert_owner(session_id, current_user["id"])
        result = await router.end_session(session_id)
        # 保存报告到数据库
        await _persist_mock_report(session_id, result)
        return result
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get("/api/mock/interview/state/{session_id}")
async def mock_interview_state(session_id: str,
                                current_user: dict = Depends(get_current_user)):
    """获取拟真面试状态"""
    try:
        _state.mock_interview_router.assert_owner(session_id, current_user["id"])
        state = await _state.mock_interview_router.get_session_state(session_id)
        return state
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get("/api/mock/interview/report/{session_id}")
async def mock_interview_report(session_id: str,
                                 current_user: dict = Depends(get_current_user)):
    """获取拟真面试报告"""
    try:
        _state.mock_interview_router.assert_owner(session_id, current_user["id"])
        engine = _state.mock_interview_router.get_session(session_id)
        return {
            "session_id": session_id,
            "coverage": engine.get_coverage_report(),
            "total_questions": len([h for h in engine.state.get("history", []) if h.get("type") == "question"]),
            "history": engine.state.get("history", []),
            "phase": engine.state.get("phase"),
        }
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError:
        # 引擎不在内存（服务重启后）时从数据库读取持久化报告
        session = await load_owned_session(session_id, current_user)
        report = session.get("report", {}) or {}
        return {
            "session_id": session_id,
            "coverage": report.get("coverage", {}),
            "total_questions": report.get("total_questions", 0),
            "history": report.get("history", session.get("history", [])),
            "phase": report.get("phase", "completed"),
        }


@router.get("/api/mock/interview/history")
async def mock_interview_history(current_user: dict = Depends(get_current_user)):
    """获取用户的拟真面试历史记录"""
    try:
        sessions = await db.list_sessions(user_id=current_user["id"])
        mock_sessions = [s for s in sessions if s.get("type") == "mock"]
        return {"sessions": mock_sessions[:50]}
    except Exception as e:
        logger.warning(f"获取拟真面试历史失败: {e}")
        return {"sessions": []}


# ----- 断点续面（方案 D3）-----

@router.get("/api/mock/interview/checkpoints")
async def mock_interview_checkpoints(current_user: dict = Depends(get_current_user)):
    """列出当前用户可恢复的拟真面试断点。"""
    return {"checkpoints": _state.mock_interview_router.list_checkpoints(current_user["id"])}


@router.post("/api/mock/interview/resume/{session_id}")
async def mock_interview_resume(session_id: str,
                                 current_user: dict = Depends(get_current_user)):
    """从断点恢复面试：历史问答与阶段完整保留。"""
    try:
        return await _state.mock_interview_router.resume_checkpoint(session_id, current_user["id"])
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.delete("/api/mock/interview/checkpoint/{session_id}")
async def mock_interview_discard(session_id: str,
                                  current_user: dict = Depends(get_current_user)):
    """放弃一个未完成的面试断点。"""
    mock_router = _state.mock_interview_router
    try:
        if not mock_router.load_checkpoint(session_id, current_user["id"]):
            raise HTTPException(404, "断点不存在")
        mock_router.delete_checkpoint(session_id)
        mock_router.release_session(session_id)
        return {"message": "已放弃该断点"}
    except PermissionError as e:
        raise HTTPException(403, str(e))


# ----- 拟真面试 WebSocket -----

@router.websocket("/api/mock/interview/ws/{session_id}")
async def mock_interview_ws(websocket: WebSocket, session_id: str):
    """拟真面试 WebSocket 实时通信

    消息协议（JSON）：
    服务端 → 客户端: question, evaluation, audio, end, error
    客户端 → 服务端: answer, time_update, end_request, pong
    """
    await websocket.accept()
    logger.info(f"拟真面试 WebSocket 连接: session={session_id}")

    # 首帧鉴权：{"type":"auth","token":"<JWT>"}——WS 无法用 HTTPBearer 依赖
    try:
        auth_msg = await asyncio.wait_for(websocket.receive_json(), timeout=10.0)
        payload = decode_access_token(str(auth_msg.get("token", ""))) if isinstance(auth_msg, dict) else None
        uid = int(payload.get("sub", 0)) if payload else 0
    except (asyncio.TimeoutError, Exception):
        uid = 0
    if not uid:
        await websocket.send_json({"type": "error", "message": "未授权", "code": "unauthorized"})
        await websocket.close()
        return

    try:
        # 验证会话存在 + 归属校验
        try:
            _state.mock_interview_router.assert_owner(session_id, uid)
            engine = _state.mock_interview_router.get_session(session_id)
        except PermissionError:
            await websocket.send_json({"type": "error", "message": "无权访问该会话", "code": "forbidden"})
            await websocket.close()
            return
        except ValueError:
            await websocket.send_json({"type": "error", "message": "会话不存在", "code": "session_not_found"})
            await websocket.close()
            return

        # 流式推送第一题的音频（WebSocket 流式路径）
        # 不发送 question 消息，因为前端已在 REST create_session 响应中获得第一题
        import base64 as _b64
        if engine.state.get("current_question"):
            async for stage, payload in engine.stream_first_question_audio():
                if stage == "audio_chunk":
                    await websocket.send_json({
                        "type": "audio_chunk",
                        "data": _b64.b64encode(payload).decode("utf-8"),
                    })
                elif stage == "audio_done":
                    await websocket.send_json({
                        "type": "audio_done",
                        "audio_url": payload,
                    })

        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")

            if msg_type == "answer":
                answer_text = data.get("text", "")
                elapsed = data.get("elapsed_minutes")

                # 流式处理回答（评估逐 token 推送）
                async for stage, payload in _state.mock_interview_router.handle_answer_stream(session_id, answer_text, elapsed):
                    if stage == "eval_token":
                        # 流式推送评估 token
                        await websocket.send_json({
                            "type": "eval_token",
                            "token": payload,
                        })
                    elif stage == "eval_result":
                        # 发送完整评估结果
                        await websocket.send_json({
                            "type": "evaluation",
                            **payload,
                        })
                    elif stage == "question_start":
                        # 新题开始，通知前端停止旧题音频
                        await websocket.send_json({
                            "type": "clear_audio",
                        })
                    elif stage == "switch_interviewer":
                        # 面试官切换信号（在音频流之前发送）
                        await websocket.send_json({
                            "type": "switch_interviewer",
                            "from": payload["from"],
                            "to": payload["to"],
                        })
                    elif stage == "question_token":
                        # 流式推送问题文本 token
                        await websocket.send_json({
                            "type": "question_token",
                            "token": payload,
                        })
                    elif stage == "audio_chunk":
                        # 流式推送音频 chunk（base64 编码）
                        await websocket.send_json({
                            "type": "audio_chunk",
                            "data": _b64.b64encode(payload).decode("utf-8"),
                        })
                    elif stage == "audio_done":
                        # 音频流结束
                        await websocket.send_json({
                            "type": "audio_done",
                            "audio_url": payload,
                        })
                    elif stage == "result":
                        if payload.get("completed"):
                            await _persist_mock_report(session_id, payload)
                            await websocket.send_json({
                                "type": "end",
                                "session_id": session_id,
                                "reason": "completed",
                                "total_questions": payload.get("total_questions", 0),
                                "coverage": payload.get("coverage"),
                            })
                            break
                        else:
                            # 发送下一题（文本已通过 question_token 流式推送）
                            msg = {
                                "type": "question",
                                "streamed": True,  # 前端不必重建 DOM
                                "question_text": payload.get("next_question_text", ""),
                                "interviewer_name": payload.get("interviewer_name", ""),
                                "interviewer_index": payload.get("interviewer_index"),
                                "phase": payload.get("phase"),
                                "elapsed_minutes": payload.get("elapsed_minutes"),
                                "audio_url": payload.get("audio_url"),
                            }
                            if payload.get("switch_from") and payload.get("switch_to"):
                                msg["switch_from"] = payload["switch_from"]
                                msg["switch_to"] = payload["switch_to"]
                            await websocket.send_json(msg)

            elif msg_type == "time_update":
                elapsed = data.get("elapsed_minutes")
                try:
                    engine = _state.mock_interview_router.get_session(session_id)
                    from backend.mock_interview.mock_state import update_elapsed_time
                    engine.state = update_elapsed_time(engine.state, elapsed)
                except ValueError:
                    pass

            elif msg_type == "end_request":
                result = await _state.mock_interview_router.end_session(session_id)
                await _persist_mock_report(session_id, result)
                await websocket.send_json({
                    "type": "end",
                    "session_id": session_id,
                    "reason": data.get("reason", "user_request"),
                    "total_questions": result.get("total_questions", 0),
                    "coverage": result.get("coverage"),
                })
                break

            elif msg_type == "pong":
                await websocket.send_json({"type": "pong"})

            else:
                await websocket.send_json({
                    "type": "error",
                    "message": f"未知消息类型: {msg_type}",
                    "code": "unknown_type",
                })

    except WebSocketDisconnect:
        logger.info(f"拟真面试 WebSocket 断开: session={session_id}")
    except Exception as e:
        logger.error(f"拟真面试 WebSocket 错误 [{session_id}]: {e}")
        try:
            await websocket.send_json({"type": "error", "message": str(e), "code": "internal_error"})
        except Exception:
            pass


