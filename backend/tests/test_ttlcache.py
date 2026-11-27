"""方案 C3：TTL+LRU 缓存模块单元测试。"""
import time
import asyncio

from backend.ttlcache import TTLCache


class TestBasicDictInterface:
    def test_get_set_delete(self):
        c = TTLCache()
        c["a"] = 1
        assert c["a"] == 1
        assert c.get("a") == 1
        assert c.get("missing") is None
        assert "a" in c
        del c["a"]
        assert "a" not in c

    def test_len_iter_pop(self):
        c = TTLCache()
        c["a"], c["b"] = 1, 2
        assert len(c) == 2
        assert set(iter(c)) == {"a", "b"}
        assert c.pop("a") == 1
        assert c.pop("missing", 99) == 99
        assert len(c) == 1

    def test_clear(self):
        c = TTLCache()
        c["a"] = 1
        c.clear()
        assert len(c) == 0


class TestTTL:
    def test_expired_on_read(self):
        c = TTLCache(ttl=0.05)
        c["k"] = "v"
        assert c["k"] == "v"
        time.sleep(0.08)
        try:
            c["k"]
            assert False, "应当抛出 KeyError"
        except KeyError:
            pass
        assert "k" not in c

    def test_purge_expired(self):
        c = TTLCache(ttl=0.05)
        c["a"], c["b"] = 1, 2
        time.sleep(0.08)
        assert c.purge_expired() == 2
        assert len(c) == 0

    def test_per_item_ttl(self):
        c = TTLCache(ttl=10)
        c.set("short", 1, ttl=0.03)
        c.set("long", 2, ttl=10)
        time.sleep(0.05)
        assert "short" not in c
        assert c["long"] == 2

    def test_no_expiry_when_zero(self):
        c = TTLCache(ttl=0)
        c["k"] = "v"
        time.sleep(0.02)
        assert c["k"] == "v"


class TestLRU:
    def test_maxsize_evicts_lru(self):
        c = TTLCache(maxsize=2)
        c["a"], c["b"] = 1, 2
        _ = c["a"]  # touch a，使 b 成为最久未用
        c["c"] = 3
        assert "b" not in c
        assert c["a"] == 1
        assert c["c"] == 3

    def test_evict_callback(self):
        events = []
        c = TTLCache(maxsize=1, on_evict=lambda k, v, r: events.append((k, v, r)))
        c["a"] = 1
        c["b"] = 2  # a 被 LRU 淘汰
        assert ("a", 1, "lru") in events

    def test_expired_callback(self):
        events = []
        c = TTLCache(ttl=0.03, on_evict=lambda k, v, r: events.append((k, v, r)))
        c["k"] = "v"
        time.sleep(0.05)
        c.purge_expired()
        assert ("k", "v", "expired") in events


class TestStats:
    def test_stats_shape(self):
        c = TTLCache(ttl=60, maxsize=10, name="test")
        c["k"] = "v"
        s = c.stats()
        assert s["name"] == "test"
        assert s["size"] == 1
        assert s["maxsize"] == 10
        assert s["ttl"] == 60
