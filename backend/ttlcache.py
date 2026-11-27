"""带 TTL 过期与 LRU 容量上限的内存缓存（方案 C3）。

用来替代散落各处的裸 ``dict``，解决两个问题：

1. **内存泄漏**：条目带过期时间，读取时惰性删除 + 后台定时 purge；
2. **无界增长**：超过 ``maxsize`` 时按 LRU（最久未使用）淘汰。

实现 ``collections.abc.MutableMapping``，因此 ``cache[k]``、``cache.get(k)``、
``cache.pop(k, None)``、``k in cache``、``len(cache)``、``for k in cache``
等字典式操作全部兼容——现有调用代码无需改动。

单 worker 策略
--------------
本缓存是**进程内**结构，适用于单机单 worker 部署（项目当前形态）。
若将来要多实例，需换成 Redis 等外部存储；这个替换只需改各 ``TTLCache``
实例的构造，不影响业务代码（因为接口是标准 Mapping）。
"""
import logging
import threading
import time
from collections.abc import MutableMapping
from typing import Any, Callable, Optional

logger = logging.getLogger("mockmate")


class TTLCache(MutableMapping):
    """线程安全的 TTL + LRU 缓存。

    Parameters
    ----------
    ttl : float
        默认过期秒数。``<= 0`` 表示永不过期。
    maxsize : int
        最大条目数，超过时淘汰最久未访问项。``<= 0`` 表示无上限。
    on_evict : callable, optional
        淘汰/过期时回调，签名 ``(key, value, reason)``，reason 为
        ``"expired"`` / ``"lru"`` / ``"explicit"``。可用于取消 asyncio.Task。
    name : str
        日志标识。
    """

    def __init__(
        self,
        ttl: float = 0,
        maxsize: int = 0,
        on_evict: Optional[Callable[[Any, Any, str], None]] = None,
        name: str = "cache",
    ):
        self._ttl = float(ttl)
        self._maxsize = int(maxsize)
        self._on_evict = on_evict
        self._name = name
        # key -> (value, expire_at, last_access)
        self._data: dict[Any, tuple] = {}
        self._lock = threading.RLock()

    # -------- MutableMapping 接口 --------

    def __getitem__(self, key):
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                raise KeyError(key)
            value, expire_at, _ = entry
            if expire_at and time.time() > expire_at:
                self._drop(key, "expired")
                raise KeyError(key)
            # LRU touch
            self._data[key] = (value, expire_at, time.time())
            return value

    def __setitem__(self, key, value):
        self.set(key, value)

    def __delitem__(self, key):
        with self._lock:
            if key not in self._data:
                raise KeyError(key)
            self._drop(key, "explicit")

    def __iter__(self):
        with self._lock:
            self._purge_locked()
            return iter(list(self._data.keys()))

    def __len__(self):
        with self._lock:
            self._purge_locked()
            return len(self._data)

    def __contains__(self, key):
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return False
            if entry[1] and time.time() > entry[1]:
                self._drop(key, "expired")
                return False
            return True

    # -------- 扩展 API --------

    def set(self, key, value, ttl: Optional[float] = None):
        """写入条目，可为该项单独指定 TTL。"""
        with self._lock:
            expire_at = 0.0
            eff_ttl = self._ttl if ttl is None else float(ttl)
            if eff_ttl > 0:
                expire_at = time.time() + eff_ttl
            self._data[key] = (value, expire_at, time.time())
            # LRU 淘汰
            if self._maxsize > 0:
                while len(self._data) > self._maxsize:
                    victim = min(self._data, key=lambda k: self._data[k][2])
                    self._drop(victim, "lru")

    def purge_expired(self) -> int:
        """清理所有过期条目，返回清理数量。供后台定时任务调用。"""
        with self._lock:
            return self._purge_locked()

    def clear(self):
        with self._lock:
            for key in list(self._data):
                self._drop(key, "explicit")

    def stats(self) -> dict:
        """返回缓存统计（供 /api/status 诊断）。"""
        with self._lock:
            now = time.time()
            expired = sum(
                1 for _, exp, _ in self._data.values() if exp and now > exp
            )
            return {
                "name": self._name,
                "size": len(self._data),
                "expired": expired,
                "maxsize": self._maxsize,
                "ttl": self._ttl,
            }

    # -------- 内部 --------

    def _drop(self, key, reason: str):
        """删除单个条目并触发回调（调用方需持有 self._lock）。"""
        entry = self._data.pop(key, None)
        if entry is None:
            return
        if self._on_evict:
            try:
                self._on_evict(key, entry[0], reason)
            except Exception as e:
                logger.warning(f"[{self._name}] on_evict 回调异常: {e}")

    def _purge_locked(self) -> int:
        """内部清理（调用方需持有 self._lock）。"""
        now = time.time()
        expired = [k for k, (_, exp, _) in self._data.items() if exp and now > exp]
        for k in expired:
            self._drop(k, "expired")
        return len(expired)


__all__ = ["TTLCache"]
