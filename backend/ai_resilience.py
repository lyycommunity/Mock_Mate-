"""AI 调用的容错与预算控制（方案 D2）

统一提供：
- retry + 指数退避（带抖动），避免瞬时故障直接失败或惊群；
- 按 provider 的 CircuitBreaker，连续失败后快速失败并定期半开探测；
- BudgetLimiter：并发信号量 + 每分钟调用数/token 双预算，防止并发尖峰烧 Key。

零新增依赖，全部基于标准库 asyncio。所有阈值可用环境变量调整。
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import threading
import time
from collections import deque
from typing import Callable, Optional

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = max(1, int(os.environ.get("AI_MAX_ATTEMPTS", "3")))
BACKOFF_BASE = float(os.environ.get("AI_BACKOFF_BASE", "0.5"))
BACKOFF_CAP = float(os.environ.get("AI_BACKOFF_CAP", "4.0"))
MAX_CONCURRENCY = max(1, int(os.environ.get("AI_MAX_CONCURRENCY", "8")))
MAX_CALLS_PER_MINUTE = max(0, int(os.environ.get("AI_MAX_CALLS_PER_MINUTE", "120")))
MAX_TOKENS_PER_MINUTE = max(0, int(os.environ.get("AI_MAX_TOKENS_PER_MINUTE", "200000")))
FAILURE_THRESHOLD = max(1, int(os.environ.get("AI_CIRCUIT_FAILURE_THRESHOLD", "3")))
CIRCUIT_RESET_SECONDS = float(os.environ.get("AI_CIRCUIT_RESET_SECONDS", "30"))
WINDOW_SECONDS = 60.0


class CircuitBreaker:
    """按 provider 隔离的熔断器。"""

    CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"

    def __init__(self, name: str, failure_threshold: int = FAILURE_THRESHOLD,
                 reset_seconds: float = CIRCUIT_RESET_SECONDS):
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_seconds = reset_seconds
        self.state = self.CLOSED
        self.failures = 0
        self._opened_at = 0.0
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self.state == self.OPEN:
                if time.monotonic() - self._opened_at < self.reset_seconds:
                    return False
                self.state = self.HALF_OPEN
                return True
            return True

    def record_success(self) -> None:
        with self._lock:
            self.failures = 0
            self.state = self.CLOSED

    def record_failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.failure_threshold:
                self.state = self.OPEN
                self._opened_at = time.monotonic()
                logger.warning("AI 提供商 %s 触发熔断，%ss 后重试", self.name, self.reset_seconds)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "failures": self.failures,
                "reset_seconds": self.reset_seconds,
            }


class CircuitBreakerRegistry:
    def __init__(self):
        self._breakers: dict[str, CircuitBreaker] = {}
        self._lock = threading.Lock()

    def get(self, name: str) -> CircuitBreaker:
        with self._lock:
            if name not in self._breakers:
                self._breakers[name] = CircuitBreaker(name)
            return self._breakers[name]

    def snapshot(self) -> dict:
        with self._lock:
            return {name: breaker.snapshot() for name, breaker in self._breakers.items()}


class BudgetLimiter:
    """并发 + 频率 + token 预算限流器。max_* 为 0 表示不限制该项。"""

    def __init__(self, max_concurrency: int = MAX_CONCURRENCY,
                 max_calls_per_minute: int = MAX_CALLS_PER_MINUTE,
                 max_tokens_per_minute: int = MAX_TOKENS_PER_MINUTE):
        self.max_concurrency = max_concurrency
        self.max_calls_per_minute = max_calls_per_minute
        self.max_tokens_per_minute = max_tokens_per_minute
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._lock = asyncio.Lock()
        self._calls: deque = deque()
        self._tokens: deque = deque()  # (timestamp, tokens)

    @staticmethod
    def _now() -> float:
        return time.monotonic()

    def _prune(self) -> None:
        cutoff = self._now() - WINDOW_SECONDS
        while self._calls and self._calls[0] < cutoff:
            self._calls.popleft()
        while self._tokens and self._tokens[0][0] < cutoff:
            self._tokens.popleft()

    async def __aenter__(self):
        if self.max_concurrency > 0:
            await self._semaphore.acquire()
        try:
            async with self._lock:
                self._prune()
                if self.max_calls_per_minute > 0 and len(self._calls) >= self.max_calls_per_minute:
                    raise RuntimeError("AI 调用频率超出预算，请稍后再试")
                self._calls.append(self._now())
        except BaseException:
            if self.max_concurrency > 0:
                self._semaphore.release()
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self.max_concurrency > 0:
            self._semaphore.release()

    async def consume_tokens(self, tokens) -> None:
        try:
            tokens = int(tokens)
        except (TypeError, ValueError):
            return
        if tokens <= 0:
            return
        async with self._lock:
            self._prune()
            used = sum(item[1] for item in self._tokens)
            if self.max_tokens_per_minute > 0 and used + tokens > self.max_tokens_per_minute:
                raise RuntimeError("AI token 预算超出，请稍后再试")
            self._tokens.append((self._now(), tokens))

    def snapshot(self) -> dict:
        self._prune()
        return {
            "in_use": self.max_concurrency - self._semaphore._value,
            "max_concurrency": self.max_concurrency,
            "calls_last_minute": len(self._calls),
            "max_calls_per_minute": self.max_calls_per_minute,
            "tokens_last_minute": sum(item[1] for item in self._tokens),
            "max_tokens_per_minute": self.max_tokens_per_minute,
        }


async def retry_with_backoff(
    fn: Callable,
    attempts: int = MAX_ATTEMPTS,
    base: float = BACKOFF_BASE,
    cap: float = BACKOFF_CAP,
) -> object:
    """异步重试，指数退避 + 抖动；最后一次失败原样抛出。"""
    last_error = None
    for attempt in range(attempts):
        try:
            return await fn()
        except Exception as exc:
            last_error = exc
            if attempt + 1 < attempts:
                delay = min(cap, base * (2 ** attempt)) * (0.75 + 0.5 * random.random())
                logger.debug("AI 调用失败（第 %s 次），%.2fs 后重试: %s", attempt + 1, delay, exc)
                await asyncio.sleep(delay)
    raise last_error


# 进程级共享实例：所有 AIClient（含 with_keys 临时实例）共用预算与熔断状态
ai_breakers = CircuitBreakerRegistry()
ai_budget = BudgetLimiter()
