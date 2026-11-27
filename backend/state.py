"""MockMate 共享状态与依赖注入。

集中存放原先散落在 main.py 模块级的全局实例、内存状态、AI Key 依赖工厂
与会话归属校验，供 main.py 及后续按域拆分的 routes/* 共同引用。

注意：mailer 与 mock_interview_router 在 lifespan 中会被重新赋值，
外部必须通过 ``state.mailer`` / ``state.mock_interview_router`` 访问，
不能用 ``from .state import mailer``（那会绑定旧的 None 值）。
其余对象为单例或原地修改的容器，可安全使用 from-import。
"""
import asyncio
import logging
from typing import Optional

from fastapi import HTTPException, Header, Depends

from .config import ALLOW_SHARED_API_KEY
from .ai_client import AIClient
from .settings_crypto import decrypt_key
from .database import db
from .auth import get_current_user_optional
from .interview_engine import InterviewEngine, QuestionPool
from .mock_interview.interviewer_config import InterviewerManager
from .ttlcache import TTLCache

logger = logging.getLogger("mockmate")

# -------- 全局实例 --------
ai = AIClient()
mailer = None  # 在 lifespan 中初始化
mock_interview_router = None  # 在 lifespan 中初始化
interviewer_manager = InterviewerManager()

# 各类面试默认总题数
ROUND_TOTALS = {
    "written": 20,
    "tech_1": 8,
    "tech_2": 6,
    "comprehensive": 6,
}

# -------- 内存状态（TTL + LRU，方案 C3）--------
# 单机单 worker 策略：进程内缓存，超过 TTL 或容量上限自动淘汰。
# 相比裸 dict，避免会话/题池长期残留导致内存泄漏。

def _cancel_task_on_evict(key, task: asyncio.Task, reason: str):
    """后台任务被淘汰时主动取消，避免孤儿协程。"""
    if isinstance(task, asyncio.Task) and not task.done():
        task.cancel()
        logger.debug(f"[ttl] 取消后台任务 {key} ({reason})")

# 面试题库池：4 小时过期，最多 200 个会话
_question_pools: TTLCache = TTLCache(ttl=4 * 3600, maxsize=200, name="question_pools")

# 笔试后台预生成：任务 1 小时过期（含取消），结果 2 小时过期，各最多 100 条
_written_bg_tasks: TTLCache = TTLCache(
    ttl=3600, maxsize=100, on_evict=_cancel_task_on_evict, name="written_bg_tasks",
)
_written_bg_results: TTLCache = TTLCache(ttl=2 * 3600, maxsize=100, name="written_bg_results")


def purge_all_expired() -> dict:
    """清理所有 TTL 缓存的过期项，返回各缓存统计（供后台任务与健康检查用）。"""
    return {
        "question_pools": _question_pools.stats(),
        "written_bg_tasks": _written_bg_tasks.stats(),
        "written_bg_results": _written_bg_results.stats(),
    }


async def ttl_janitor(interval_seconds: int = 300):
    """后台定期清理过期内存条目，随 app lifespan 启停。"""
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            _question_pools.purge_expired()
            _written_bg_tasks.purge_expired()
            _written_bg_results.purge_expired()
            logger.debug("[ttl] 已清理过期内存条目")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning(f"[ttl] 清理任务异常: {e}")


async def _background_written_batch(
    session_id: str, total: int, resume: str, profile: dict,
    used_questions: set,
):
    """后台并发生成下一批笔试题，完成后存入结果池"""
    try:
        engine = InterviewEngine(ai)
        qs = await engine.pre_generate_written(total, resume, profile, used_questions)
        _written_bg_results[session_id] = qs
    except Exception as e:
        logger.error(f"后台生成笔试题失败 [{session_id}]: {e}")
        _written_bg_results[session_id] = []
    finally:
        _written_bg_tasks.pop(session_id, None)


async def background_refill(session_id: str, pool: QuestionPool, resume: str, profile: dict, round_name: str):
    """后台补题任务"""
    try:
        engine = InterviewEngine(ai)
        await engine.refill_pool(pool, resume, profile, round_name, used_questions=set())
        logger.info(f"后台补题完成 [{session_id}]: 池中 easy={len(pool.easy)} medium={len(pool.medium)} hard={len(pool.hard)}")
    except Exception as e:
        logger.error(f"后台补题失败 [{session_id}]: {e}")


# -------- API Key 解析：请求头（旧前端兼容）→ 用户设置 → 全局 --------

AI_PROVIDERS = ("mimo", "deepseek", "qwen", "zhipu")
MODEL_CONFIG_KEYS = (
    "qwen_reasoner_model", "qwen_chat_model", "qwen_written_eval_model", "qwen_tts_model",
    "zhipu_reasoner_model", "zhipu_chat_model", "zhipu_written_eval_model", "zhipu_tts_model",
)


def _build_user_ai_dependency(require_key: bool):
    """构建 get_user_ai 依赖

    Key 解析优先级：请求头（旧前端兼容）→ 登录用户服务端设置 → 全局 .env Key。
    require_key=True 时，无任何 Key 来源且未开启全局共享则返回 401（保护 AI 路由）；
    require_key=False 时（如 /api/status）静默回退全局配置。
    """
    async def _dependency(
        x_mimo_api_key: Optional[str] = Header(None, alias="X-Mimo-Api-Key"),
        x_deepseek_api_key: Optional[str] = Header(None, alias="X-Deepseek-Api-Key"),
        x_qwen_api_key: Optional[str] = Header(None, alias="X-Qwen-Api-Key"),
        x_qwen_model_reasoner: Optional[str] = Header(None, alias="X-Qwen-Model-Reasoner"),
        x_qwen_model_chat: Optional[str] = Header(None, alias="X-Qwen-Model-Chat"),
        x_qwen_model_written_eval: Optional[str] = Header(None, alias="X-Qwen-Model-Written-Eval"),
        x_qwen_tts_model: Optional[str] = Header(None, alias="X-Qwen-Tts-Model"),
        x_zhipu_api_key: Optional[str] = Header(None, alias="X-Zhipu-Api-Key"),
        x_zhipu_model_reasoner: Optional[str] = Header(None, alias="X-Zhipu-Model-Reasoner"),
        x_zhipu_model_chat: Optional[str] = Header(None, alias="X-Zhipu-Model-Chat"),
        x_zhipu_model_written_eval: Optional[str] = Header(None, alias="X-Zhipu-Model-Written-Eval"),
        x_zhipu_tts_model: Optional[str] = Header(None, alias="X-Zhipu-Tts-Model"),
        x_ai_provider: Optional[str] = Header(None, alias="X-Ai-Provider"),
        current_user: Optional[dict] = Depends(get_current_user_optional),
    ) -> AIClient:
        has_any_key = x_mimo_api_key or x_deepseek_api_key or x_qwen_api_key or x_zhipu_api_key
        if has_any_key:
            # 旧前端兼容：请求头优先
            return ai.with_keys(
                mimo_key=x_mimo_api_key,
                deepseek_key=x_deepseek_api_key,
                qwen_key=x_qwen_api_key,
                qwen_reasoner_model=x_qwen_model_reasoner,
                qwen_chat_model=x_qwen_model_chat,
                qwen_written_eval_model=x_qwen_model_written_eval,
                qwen_tts_model=x_qwen_tts_model,
                zhipu_key=x_zhipu_api_key,
                zhipu_reasoner_model=x_zhipu_model_reasoner,
                zhipu_chat_model=x_zhipu_model_chat,
                zhipu_written_eval_model=x_zhipu_model_written_eval,
                zhipu_tts_model=x_zhipu_tts_model,
                provider=x_ai_provider,
            )
        # 登录用户：读取服务端设置
        if current_user:
            settings = await db.get_user_settings(current_user["id"])
            if settings and any(settings.get("keys", {}).values()):
                user_models = settings.get("models", {}) or {}
                return ai.with_keys(
                    mimo_key=decrypt_key(settings["keys"].get("mimo")),
                    deepseek_key=decrypt_key(settings["keys"].get("deepseek")),
                    qwen_key=decrypt_key(settings["keys"].get("qwen")),
                    qwen_reasoner_model=user_models.get("qwen_reasoner_model"),
                    qwen_chat_model=user_models.get("qwen_chat_model"),
                    qwen_written_eval_model=user_models.get("qwen_written_eval_model"),
                    qwen_tts_model=user_models.get("qwen_tts_model"),
                    zhipu_key=decrypt_key(settings["keys"].get("zhipu")),
                    zhipu_reasoner_model=user_models.get("zhipu_reasoner_model"),
                    zhipu_chat_model=user_models.get("zhipu_chat_model"),
                    zhipu_written_eval_model=user_models.get("zhipu_written_eval_model"),
                    zhipu_tts_model=user_models.get("zhipu_tts_model"),
                    provider=settings.get("provider") or x_ai_provider,
                )
        if x_ai_provider:
            return ai.with_keys(provider=x_ai_provider)
        if require_key and not ALLOW_SHARED_API_KEY:
            raise HTTPException(401, "请提供 API Key（在设置页配置，或通过 X-*-Api-Key 请求头提供）")
        if not has_any_key and not x_ai_provider:
            logger.warning("未提供 API Key 的请求正在使用全局配置的 Key（如需关闭请设置 ALLOW_SHARED_API_KEY=false）")
        return ai
    return _dependency


get_user_ai = _build_user_ai_dependency(require_key=True)
get_user_ai_optional = _build_user_ai_dependency(require_key=False)


async def load_owned_session(session_id: str, current_user: dict) -> dict:
    """加载会话并强制校验归属：仅会话所有者可访问，杜绝越权读写。"""
    session = await db.load_session(session_id)
    if not session:
        raise HTTPException(404, "会话不存在")
    owner = session.get("user_id")
    if owner is not None and str(owner) != str(current_user["id"]):
        raise HTTPException(403, "无权访问该会话")
    return session
