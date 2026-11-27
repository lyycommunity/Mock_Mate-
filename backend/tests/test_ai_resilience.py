"""D2：AI 重试退避、熔断与预算控制测试"""
import asyncio
import time

import pytest

from backend.ai_resilience import (
    CircuitBreaker, BudgetLimiter, retry_with_backoff, ai_breakers,
)
from backend.ai_client import AIClient


def test_circuit_breaker_state_machine():
    cb = CircuitBreaker("unit", failure_threshold=2, reset_seconds=0.01)
    assert cb.allow() and cb.state == cb.CLOSED
    cb.record_failure()
    assert cb.allow()  # 未达阈值
    cb.record_failure()
    assert cb.state == cb.OPEN and not cb.allow()
    time.sleep(0.02)
    assert cb.allow() and cb.state == cb.HALF_OPEN
    cb.record_success()
    assert cb.state == cb.CLOSED and cb.snapshot()["failures"] == 0


@pytest.mark.asyncio
async def test_retry_with_backoff():
    calls = []

    async def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("临时故障")
        return "成功"

    result = await retry_with_backoff(flaky, attempts=3, base=0.001, cap=0.002)
    assert result == "成功" and len(calls) == 3

    async def always_fail():
        raise ValueError("一直失败")

    with pytest.raises(ValueError):
        await retry_with_backoff(always_fail, attempts=2, base=0.001, cap=0.002)


@pytest.mark.asyncio
async def test_budget_concurrency_and_limits():
    limiter = BudgetLimiter(max_concurrency=2, max_calls_per_minute=0, max_tokens_per_minute=0)
    gate = asyncio.Event()
    peak = 0
    active = 0

    async def worker():
        nonlocal peak, active
        async with limiter:
            active += 1
            peak = max(peak, active)
            await gate.wait()
            active -= 1

    tasks = [asyncio.create_task(worker()) for _ in range(5)]
    await asyncio.sleep(0.05)
    assert limiter.snapshot()["in_use"] == 2
    gate.set()
    await asyncio.gather(*tasks)
    assert peak == 2 and limiter.snapshot()["in_use"] == 0

    strict = BudgetLimiter(max_concurrency=4, max_calls_per_minute=1, max_tokens_per_minute=100)
    async with strict:
        pass
    with pytest.raises(RuntimeError, match="频率"):
        async with strict:
            pass
    await strict.consume_tokens(60)
    with pytest.raises(RuntimeError, match="token"):
        await strict.consume_tokens(50)


class FakeProvider:
    def __init__(self, result=None, fail=False, chunks=None):
        self.ready = True
        self.result = result
        self.fail = fail
        self.chunks = chunks or []
        self.calls = 0
        self.last_usage = {}
        self.last_latency_ms = 1.0

    async def _maybe_fail(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("供应商故障")

    async def reason(self, messages, **kwargs):
        await self._maybe_fail()
        return self.result

    async def chat_standard(self, messages, **kwargs):
        return await self.reason(messages, **kwargs)

    async def written_eval(self, messages, **kwargs):
        return await self.reason(messages, **kwargs)

    async def stream_reason(self, messages, **kwargs):
        await self._maybe_fail()
        for chunk in self.chunks:
            yield chunk


def _client(monkeypatch, mimo, deepseek):
    monkeypatch.setattr("backend.ai_client.MAX_ATTEMPTS", 2)
    monkeypatch.setattr("backend.ai_client.BACKOFF_BASE", 0.001)
    monkeypatch.setattr("backend.ai_client.BACKOFF_CAP", 0.002)
    monkeypatch.setattr(
        "backend.ai_client.ai_budget",
        BudgetLimiter(max_concurrency=8, max_calls_per_minute=0, max_tokens_per_minute=0),
    )
    client = AIClient.__new__(AIClient)
    client.mimo = mimo
    client.deepseek = deepseek
    client.qwen = FakeProvider("unused")
    client.zhipu = FakeProvider("unused")
    client._provider = "mimo"
    client._last_used_client = mimo
    return client


@pytest.mark.asyncio
async def test_reason_falls_back_and_records_breaker(monkeypatch):
    failing = FakeProvider(fail=True)
    backup = FakeProvider("备用供应商答案")
    client = _client(monkeypatch, failing, backup)
    for name in ("mimo", "deepseek"):
        ai_breakers.get(name).record_success()
    result = await client.reason([{"role": "user", "content": "你好"}], max_tokens=32)
    assert result == "备用供应商答案"
    assert failing.calls == 2  # 两次尝试后退避放弃
    assert ai_breakers.get("mimo").snapshot()["failures"] == 1
    assert ai_breakers.get("deepseek").snapshot()["state"] == "closed"


@pytest.mark.asyncio
async def test_stream_reason_falls_back(monkeypatch):
    failing = FakeProvider(fail=True, chunks=[])
    backup = FakeProvider(chunks=["备", "用"])
    client = _client(monkeypatch, failing, backup)
    for name in ("mimo", "deepseek"):
        ai_breakers.get(name).record_success()
    tokens = [token async for token in client.stream_reason(
        [{"role": "user", "content": "你好"}], max_tokens=32,
    )]
    assert tokens == ["备", "用"]


@pytest.mark.asyncio
async def test_breaker_skips_open_provider(monkeypatch):
    failing = FakeProvider(fail=True)
    backup = FakeProvider("可用")
    client = _client(monkeypatch, failing, backup)
    breaker = ai_breakers.get("mimo")
    breaker.record_failure()
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state == "open"
    result = await client.chat([{"role": "user", "content": "你好"}], max_tokens=16)
    assert result == "可用"
    assert failing.calls == 0  # 熔断期间未被调用
    ai_breakers.get("mimo").record_success()
    ai_breakers.get("deepseek").record_success()
