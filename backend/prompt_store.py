"""Prompt 模板中心（方案 D1）

把散落在引擎代码里的 prompt 文案外置为可版本化的 JSON 模板，并提供：

1. 版本管理：模板按 backend/prompts/<version>/*.json 分目录存放，
   通过环境变量 PROMPT_TEMPLATE_VERSION 或运行时 use_version() 切换。
2. DB 覆盖钩子：set_db_loader(fn) 注入 (name, version) -> dict|None，
   便于以后把模板迁到 MySQL，而无需改动调用方。
3. token 统计：render/render_messages 记录每次渲染的估算 token，
   并保留 record_actual() 接收供应商返回的真实 usage。

设计约束：零新增运行时依赖（不引入 PyYAML）；模板缺失时调用方传入的
硬编码 default 原样返回，保证向后兼容、灰度切换零风险。
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
DEFAULT_VERSION = os.environ.get("PROMPT_TEMPLATE_VERSION", "v1") or "v1"


@dataclass(frozen=True)
class PromptTemplate:
    """单条模板。system/user 至少一个非空；user 用于单消息 prompt。"""

    name: str
    version: str
    system: str = ""
    user: str = ""
    description: str = ""


class _SafeDict(dict):
    """str.format_map 的宽松字典：缺失占位符保留原文，不抛 KeyError。"""

    def __missing__(self, key):
        return "{" + key + "}"


def estimate_tokens(text: str) -> int:
    """启发式估算 token 数：CJK 字符按 1.5 token，其余按 4 字符/token。

    仅用于预算与统计，不追求与具体分词器一致；供应商真实 usage 优先。
    """
    if not text:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]", text))
    rest = len(text) - cjk
    return int(cjk * 1.5 + (rest + 3) // 4)


class PromptStore:
    """线程安全的模板仓库。"""

    def __init__(self, directory=None, version=None):
        self.directory = Path(directory) if directory else PROMPTS_DIR
        self.version = version or DEFAULT_VERSION
        self._templates: dict[tuple[str, str], PromptTemplate] = {}
        self._db_loader: Optional[Callable[[str, str], Optional[dict]]] = None
        self._usage: dict[str, dict] = {}
        self._lock = threading.RLock()
        self.reload()

    # ---------- 加载 ----------

    def reload(self) -> int:
        """重新扫描磁盘模板目录，返回加载条数。"""
        loaded = {}
        if self.directory.exists():
            for version_dir in sorted(self.directory.iterdir()):
                if not version_dir.is_dir():
                    continue
                version = version_dir.name
                for path in sorted(version_dir.glob("*.json")):
                    try:
                        payload = json.loads(path.read_text(encoding="utf-8"))
                    except Exception as exc:
                        logger.warning("Prompt 模板解析失败 %s: %s", path, exc)
                        continue
                    entries = payload.get("templates") if isinstance(payload, dict) else None
                    if entries is None:
                        entries = [payload]
                    for entry in entries:
                        if not isinstance(entry, dict) or not entry.get("name"):
                            continue
                        tpl = PromptTemplate(
                            name=str(entry["name"]),
                            version=version,
                            system=str(entry.get("system") or ""),
                            user=str(entry.get("user") or ""),
                            description=str(entry.get("description") or ""),
                        )
                        loaded[(tpl.name, version)] = tpl
        with self._lock:
            self._templates = loaded
        return len(loaded)

    def set_db_loader(self, fn: Optional[Callable[[str, str], Optional[dict]]]) -> None:
        """注入数据库模板加载器。签名为 fn(name, version) -> dict | None。"""
        self._db_loader = fn

    def use_version(self, version: str) -> str:
        """切换当前版本；版本不存在时保留原值并发出警告。"""
        if any(ver == version for _, ver in self._templates):
            with self._lock:
                self.version = version
            logger.info("Prompt 模板版本切换为 %s", version)
        else:
            logger.warning("Prompt 模板版本 %s 不存在，保持 %s", version, self.version)
        return self.version

    def versions(self) -> list[str]:
        with self._lock:
            return sorted({ver for _, ver in self._templates})

    def names(self, version: Optional[str] = None) -> list[str]:
        ver = version or self.version
        with self._lock:
            return sorted(name for name, v in self._templates if v == ver or v == "v1")

    # ---------- 读取 ----------

    def get(self, name: str, version: Optional[str] = None) -> Optional[PromptTemplate]:
        """按「指定版本 → 当前版本 → v1」顺序回退查找模板。"""
        candidates = []
        if version:
            candidates.append(version)
        if self.version not in candidates:
            candidates.append(self.version)
        if "v1" not in candidates:
            candidates.append("v1")
        with self._lock:
            for ver in candidates:
                tpl = self._templates.get((name, ver))
                if tpl:
                    break
            else:
                tpl = None
        if tpl is None and self._db_loader:
            for ver in candidates:
                try:
                    row = self._db_loader(name, ver)
                except Exception as exc:
                    logger.warning("DB Prompt 模板读取失败 %s/%s: %s", name, ver, exc)
                    row = None
                if row:
                    tpl = PromptTemplate(
                        name=name, version=ver,
                        system=str(row.get("system") or ""),
                        user=str(row.get("user") or ""),
                        description=str(row.get("description") or ""),
                    )
                    break
        return tpl

    # ---------- 渲染 ----------

    def render(self, name: str, default: str = "", version: Optional[str] = None, **variables) -> str:
        """渲染单段模板；模板不存在时返回 default（向后兼容）。"""
        tpl = self.get(name, version)
        if tpl is None:
            return default
        raw = tpl.user or tpl.system
        try:
            text = raw.format_map(_SafeDict(variables))
        except (ValueError, IndexError, AttributeError) as exc:
            logger.warning("Prompt 模板渲染失败 %s: %s，回退默认文案", name, exc)
            return default
        self.record(name, text, version=tpl.version)
        return text

    def render_messages(self, name: str, default_messages: list, version: Optional[str] = None, **variables) -> list:
        """渲染 system/user 消息对；任一字段缺失时用 default_messages 补齐。"""
        tpl = self.get(name, version)
        if tpl is None or (not tpl.system and not tpl.user):
            return default_messages
        mapping = _SafeDict(variables)

        def _fmt(value):
            if not value:
                return ""
            try:
                return value.format_map(mapping)
            except (ValueError, IndexError, AttributeError) as exc:
                logger.warning("Prompt 模板渲染失败 %s: %s，回退默认文案", name, exc)
                return None

        system = _fmt(tpl.system) if tpl.system else ""
        user = _fmt(tpl.user) if tpl.user else ""
        if system is None or user is None:
            return default_messages
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        if user:
            messages.append({"role": "user", "content": user})
        if not messages:
            return default_messages
        self.record(name, system + "\n" + user, version=tpl.version)
        return messages

    # ---------- 统计 ----------

    def record(self, name: str, text: str, version: Optional[str] = None) -> None:
        with self._lock:
            slot = self._usage.setdefault(name, {
                "calls": 0, "estimated_tokens": 0, "actual_tokens": 0, "version": version,
            })
            slot["calls"] += 1
            slot["estimated_tokens"] += estimate_tokens(text)
            if version:
                slot["version"] = version

    def record_actual(self, name: str, usage: dict) -> None:
        """接收供应商返回的真实 token 用量（如 {'total_tokens': 123}）。"""
        if not isinstance(usage, dict):
            return
        total = usage.get("total_tokens") or usage.get("totalTokens")
        if not isinstance(total, (int, float)):
            return
        with self._lock:
            self._usage.setdefault(name, {
                "calls": 0, "estimated_tokens": 0, "actual_tokens": 0, "version": None,
            })["actual_tokens"] += int(total)

    def stats(self) -> dict:
        with self._lock:
            return {
                "version": self.version,
                "available_versions": self.versions(),
                "templates": {k: dict(v) for k, v in self._usage.items()},
                "total_calls": sum(v["calls"] for v in self._usage.values()),
                "total_estimated_tokens": sum(v["estimated_tokens"] for v in self._usage.values()),
                "total_actual_tokens": sum(v["actual_tokens"] for v in self._usage.values()),
            }

    def reset_stats(self) -> None:
        with self._lock:
            self._usage.clear()


# 模块级单例：引擎与路由共享同一份统计与版本状态
prompt_store = PromptStore()
