"""MockMate 主服务"""
import asyncio
import base64
import json
import logging
import os
import queue as queue_mod
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from contextlib import asynccontextmanager
import socket

from fastapi import FastAPI, HTTPException, UploadFile, File, Depends, Header, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional

import io

import dashscope
from dashscope.audio.asr import Recognition, RecognitionCallback, RecognitionResult

from pypdf import PdfReader
from docx import Document

from .config import HOST, PORT, DATA_DIR, ALLOW_SHARED_API_KEY, QWEN_API_KEY, DEV_MODE
from .asr_phrases import get_or_create_vocabulary_id
from .ai_client import AIClient
from .settings_crypto import encrypt_key, decrypt_key, mask_key
from .web_research import WebResearch
from .interview_engine import InterviewEngine, QuestionPool, load_pool_cache, save_pool_cache
from .tts import TTSEngine
from .finetune import get_collector
from .database import db
from .mail import create_mailer, send_verification_email
from .auth import (
    create_access_token, generate_code, save_code, verify_code,
    create_user, authenticate_user, get_user_by_id, email_exists,
    get_current_user, get_current_user_optional, decode_access_token, init_user_tables,
)
from .mock_interview.interviewer_config import InterviewerConfig, InterviewerManager
from .mock_interview.api_router import MockInterviewRouter
from .mock_interview.api_models import (
    MockInterviewStartRequest,
    InterviewerCreateRequest, InterviewerUpdateRequest,
)

# -------- 日志配置（控制台 + 文件）--------
DATA_DIR.mkdir(exist_ok=True)
log_file = DATA_DIR / "mockmate.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(str(log_file), encoding="utf-8", mode="a"),
    ],
)
logger = logging.getLogger("mockmate")

# -------- 共享状态与依赖（已抽离至 state.py，保持对外行为一致）--------
from . import state as _state
from .state import (
    ai, interviewer_manager, ROUND_TOTALS,
    _question_pools, _written_bg_tasks, _written_bg_results,
    AI_PROVIDERS, MODEL_CONFIG_KEYS,
    get_user_ai, get_user_ai_optional,
    load_owned_session, _background_written_batch, background_refill,
)
# mailer / mock_interview_router 在 lifespan 中会被重新赋值，统一走 _state 属性访问



@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    # 初始化用户表（在 MySQL 可用时）
    if db.available and db.pool:
        await init_user_tables(db.pool)
    # 初始化邮件发送器
    _state.mailer = create_mailer()
    logger.info("MockMate 服务启动")
    logger.info(f"  日志文件: {log_file}")
    logger.info(f"  数据库:   {'MySQL' if db.available else 'JSON 文件'}")
    for name, client in [("MiMo API", ai.mimo), ("DeepSeek", ai.deepseek), ("Qwen", ai.qwen), ("Zhipu", ai.zhipu)]:
        logger.info(f"  {name}:    {'已配置' if client.ready else '未配置'}")
    logger.info(f"  当前提供商:   {ai.provider}")
    stats = await db.cache_stats()
    logger.info(f"  缓存:         {stats['valid']} 条有效")
    # 初始化拟真面试模块
    _state.mock_interview_router = MockInterviewRouter(ai_client=ai, tts_engine=TTSEngine(ai))
    # 预热 CosyVoice 音色（在线程中阻塞直到全部就绪，确保 TTS 零等待）
    if ai.qwen and ai.qwen.api_key:
        from backend.cosyvoice_ws import warmup_all_voices
        loop = asyncio.get_event_loop()
        loop.run_in_executor(None, warmup_all_voices, ai.qwen.api_key)
    logger.info(f"  拟真面试:     已就绪")

    # 方案 C3：启动内存治理后台任务（清理过期缓存 + 僵尸会话）
    janitor_task = asyncio.create_task(_state.ttl_janitor(300))
    async def _session_janitor():
        while True:
            try:
                await asyncio.sleep(300)
                if _state.mock_interview_router:
                    n = _state.mock_interview_router.purge_stale_sessions()
                    if n:
                        logger.info(f"[ttl] 清理 {n} 个僵尸拟真会话")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"[ttl] 会话清理异常: {e}")
    session_janitor_task = asyncio.create_task(_session_janitor())
    logger.info("  内存治理:     已启动（TTL 缓存 + 僵尸会话清理）")

    yield

    # 关闭后台任务
    for t in (janitor_task, session_janitor_task):
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    await ai.close()
    await db.close()

# ==================== 业务路由（模块级导入，供工厂注册）====================
from .routes import basic, auth, resume, library, voice_basics, data, interview, mock, voice as voice_ws
# 向后兼容：历史测试/代码从 main 导入该 helper，实际定义已迁至 routes.voice
from .routes.voice import _make_wav_header  # noqa: F401

# ==================== 前端 ====================

# Vue 3 构建产物优先；未构建时回退到旧版 frontend/
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend-vue" / "dist"
if not FRONTEND_DIR.exists():
    FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


async def _serve_frontend_index():
    index = FRONTEND_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    raise HTTPException(404, "前端未构建，请先运行 cd frontend-vue && npm run build")


async def _spa_fallback(full_path: str):
    """静态文件 + SPA 回退：存在的文件直接返回，否则给 index.html（支持 history 路由）"""
    if full_path.startswith("api/"):
        raise HTTPException(404, "Not Found")
    candidate = (FRONTEND_DIR / full_path).resolve()
    root = FRONTEND_DIR.resolve()
    if (candidate == root or root in candidate.parents) and candidate.is_file():
        return FileResponse(str(candidate))
    index = FRONTEND_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    raise HTTPException(404, "Not Found")


# ==================== 应用工厂（方案 C4）====================

def create_app() -> FastAPI:
    """创建并配置 FastAPI 应用。

    工厂化后，测试可为每个用例创建独立 app 实例（隔离全局状态），
    同时模块级的 ``app = create_app()`` 保持 ``from backend.main import app``
    的向后兼容，启动脚本与前端无需改动。
    """
    application = FastAPI(title="MockMate", version="1.0.0", lifespan=lifespan)

    # CORS 白名单：生产环境必须显式配置，禁止 "*" 与 credentials 同时使用
    allowed_raw = os.environ.get("CORS_ALLOW_ORIGINS", "")
    if allowed_raw.strip():
        allowed_origins = [o.strip() for o in allowed_raw.split(",") if o.strip()]
    else:
        allowed_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 业务路由（按域注册）
    for module in (
        basic, auth, resume, library, voice_basics, data, interview, mock, voice_ws,
    ):
        application.include_router(module.router)

    # 前端路由（不进 OpenAPI）
    application.add_api_route("/", _serve_frontend_index, methods=["GET"], include_in_schema=False)
    application.add_api_route(
        "/{full_path:path}", _spa_fallback, methods=["GET"], include_in_schema=False,
    )
    return application


# 模块级默认实例：保持 `from backend.main import app` 兼容
app = create_app()


# ==================== 启动 ====================

def _get_lan_ip() -> str:
    """获取本机局域网 IP 地址，用于显示在启动横幅中。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.1)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


def _ensure_ssl_cert(cert_dir: Path) -> tuple:
    """生成自签名 SSL 证书（如果不存在），返回 (cert_path, key_path)。"""
    cert_file = cert_dir / "cert.pem"
    key_file = cert_dir / "key.pem"
    if cert_file.exists() and key_file.exists():
        return cert_file, key_file

    cert_dir.mkdir(parents=True, exist_ok=True)
    logger.info("生成自签名 SSL 证书（用于局域网麦克风访问）...")

    import subprocess
    # SAN 同时覆盖 localhost、127.0.0.1 和局域网 IP
    lan_ip = _get_lan_ip()
    san = f"DNS:localhost,DNS:127.0.0.1,IP:{lan_ip}" if lan_ip != "127.0.0.1" else "DNS:localhost,DNS:127.0.0.1"

    result = subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048",
        "-keyout", str(key_file),
        "-out", str(cert_file),
        "-days", "3650", "-nodes",
        "-subj", "/CN=MockMate",
        "-addext", f"subjectAltName={san}",
    ], capture_output=True, text=True, timeout=30)

    if result.returncode != 0:
        # 旧版 openssl 可能不支持 -addext，尝试备用方式
        result = subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key_file),
            "-out", str(cert_file),
            "-days", "3650", "-nodes",
            "-subj", "/CN=MockMate",
        ], capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            raise RuntimeError(f"SSL 证书生成失败: {result.stderr}")

    logger.info(f"自签名证书已生成: {cert_file}")
    return cert_file, key_file


def main():
    # Windows asyncio 补丁：压制 ProactorEventLoop 在客户端强制断开连接时的 ConnectionResetError 噪音
    if sys.platform == 'win32':
        from asyncio import proactor_events
        _orig_ccl = proactor_events._ProactorBasePipeTransport._call_connection_lost
        def _patched_ccl(self, exc):
            try:
                _orig_ccl(self, exc)
            except ConnectionResetError:
                pass
        proactor_events._ProactorBasePipeTransport._call_connection_lost = _patched_ccl

    import uvicorn
    lan_ip = _get_lan_ip()

    # 诊断：打印 mock 路由数
    mock_routes = [r.path for r in app.routes if 'mock' in getattr(r, 'path', '')]
    logger.info(f"Mock 路由已注册: {len(mock_routes)} 条")
    if mock_routes:
        logger.info(f"  Mock 路由列表: {mock_routes}")

    # SSL 证书（局域网 HTTPS 支持，使麦克风可用）
    ssl_cert_dir = DATA_DIR / "ssl"
    use_ssl = False
    ssl_files = None
    try:
        ssl_files = _ensure_ssl_cert(ssl_cert_dir)
        use_ssl = True
    except Exception as e:
        logger.warning(f"SSL 证书生成失败，将使用纯 HTTP（局域网麦克风不可用）: {e}")

    proto = "https" if use_ssl else "http"
    print(f"""
    +-----------------------------------+
    |        MockMate v1.0              |
    |     AI 面试模拟陪练                |
    +-----------------------------------+

    本机:     {proto}://127.0.0.1:{PORT}
    局域网:   {proto}://{lan_ip}:{PORT}
    提供商:   {ai.provider}
    MiMo:     {'[OK]' if ai.mimo.ready else '[  ]'}
    DeepSeek: {'[OK]' if ai.deepseek.ready else '[  ]'}
    Qwen:     {'[OK]' if ai.qwen.ready else '[  ]'}
    Zhipu:    {'[OK]' if ai.zhipu.ready else '[  ]'}
    日志:     {log_file}
    """)
    if use_ssl:
        print(f"    首次访问需在浏览器中接受自签名证书警告（安全 > 继续前往）")
        print()
    else:
        print(f"    局域网其他设备请使用 http://{lan_ip}:{PORT} 访问")
        if lan_ip != "127.0.0.1":
            print(f"    [提示] 如果无法访问，请检查 Windows 防火墙是否放行了 TCP 端口 {PORT}")
            print()

    ssl_kwargs = {}
    if use_ssl and ssl_files:
        ssl_kwargs = {"ssl_certfile": str(ssl_files[0]), "ssl_keyfile": str(ssl_files[1])}

    uvicorn.run(
        app,
        host=HOST,
        port=PORT,
        log_level="warning",
        **ssl_kwargs,
    )

if __name__ == "__main__":
    main()
