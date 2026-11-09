<<<<<<< HEAD
"""
Model Router — Multi-model orchestration for the QQBot agent.

Manages multiple DeepSeekClient instances (REASONING, FLASH, MULTIMODAL)
and routes tasks based on complexity classification. Inspired by Claude Code's
model tiering: lightweight model for triage/simple tasks, powerful model for
complex reasoning, vision model for image understanding.

Config is loaded from models_settings.json (git-ignored). When config is empty
or missing, all clients fall back to the default .env DeepSeek config.
"""

import json
import os
import re
from typing import Dict, Optional

from .deepseek_client import DeepSeekClient


# Fallback input window when a chat-tier section lacks `context_window`.
# NOTE: `max_tokens` in models_settings.json is the OUTPUT cap — the input
# window is a separate field consumed only by effective_context_window
# (special-session compression thresholds, PLAN.md Idea 4 Phase B).
DEFAULT_CONTEXT_WINDOW = 131072  # 128k


class ModelRouter:
    """Manages multiple LLM clients and routes tasks based on complexity.

    Loads model configurations from models_settings.json and creates
    dedicated DeepSeekClient instances for each model tier.
    """

    def __init__(self, config_path: str = None):
        if config_path is None:
            _project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            config_path = os.path.join(_project_dir, "config", "models_settings.json")
        self._config_path = config_path
        self._config = {}
        self._load_config()

        # Create clients for each model tier
        self._reasoning_client = self._create_client(self._config.get("REASONING_MODEL", {}))
        self._flash_client = self._create_client(self._config.get("FLASH_MODEL", {}))
        self._multimodal_client = self._create_client(self._config.get("MULTIMODAL_MODEL", {}))

        # Task routing config
        self._task_routing = self._config.get("task_routing", {})

    # ── Config Loading ───────────────────────────────────────────────

    def _load_config(self):
        """Load model config from JSON file. Never raises."""
        try:
            if not os.path.exists(self._config_path):
                self._config = {}
                return
            with open(self._config_path, "r", encoding="utf-8") as f:
                self._config = json.load(f)
        except (json.JSONDecodeError, IOError, OSError):
            self._config = {}

    def _create_client(self, model_config: dict) -> Optional[DeepSeekClient]:
        """Create a DeepSeekClient from a model config section.

        Returns None if api_key and api_base are both empty (will fall back
        to the default .env config on access).
        """
        api_key = model_config.get("api_key", "")
        api_base = model_config.get("api_base", "")
        model = model_config.get("model", "")

        if not api_key and not api_base:
            return None  # Caller will fall back

        try:
            client = DeepSeekClient(api_key=api_key, api_base=api_base, model=model)
            # Direct Vision gate: explicit opt-in per model section. When
            # true, turn.py attaches user-uploaded images as image_url
            # content parts to requests made with this client (see
            # lib/image_parts.py). Absent/false → text-only behaviour.
            client.supports_vision = bool(model_config.get("supports_vision", False))
            client.context_window = int(model_config.get("context_window") or 128000)
            client.output_reserve = int(model_config.get("output_reserve") or 8192)
            return client
        except Exception:
            return None

    def reload(self) -> None:
        """Re-read models_settings.json and rebuild all clients in place.

        Called by the agent_router config watcher when the panel saves a
        new model configuration, so changes take effect without a restart.
        Property accessors read these attributes per call, and client
        objects are pure config carriers (the httpx client is created per
        request), so swapping them mid-flight is safe.
        """
        self._load_config()
        self._reasoning_client = self._create_client(self._config.get("REASONING_MODEL", {}))
        self._flash_client = self._create_client(self._config.get("FLASH_MODEL", {}))
        self._multimodal_client = self._create_client(self._config.get("MULTIMODAL_MODEL", {}))
        self._task_routing = self._config.get("task_routing", {})
        # Drop the cached .env fallback so it is rebuilt on next access
        if hasattr(self, "_default"):
            del self._default

    # ── Client Access ─────────────────────────────────────────────────

    @property
    def reasoning_client(self) -> DeepSeekClient:
        """The primary reasoning model for complex tasks."""
        if self._reasoning_client is not None:
            return self._reasoning_client
        return self._default_client()

    @property
    def flash_client(self) -> DeepSeekClient:
        """The lightweight model for triage and simple tasks."""
        if self._flash_client is not None:
            return self._flash_client
        return self._default_client()

    @property
    def multimodal_client(self) -> DeepSeekClient:
        """The vision model for image understanding."""
        if self._multimodal_client is not None:
            return self._multimodal_client
        return self._default_client()

    def _default_client(self) -> DeepSeekClient:
        """Fallback client using .env config. Created once and cached."""
        if not hasattr(self, "_default"):
            try:
                self._default = DeepSeekClient()
            except Exception:
                self._default = DeepSeekClient()
        return self._default

    # ── Context Window (PLAN.md Idea 4, Phase B) ─────────────────────

    def _section_window(self, section: str) -> int:
        """Read `context_window` from a config section (fallback 128k).

        Computed per call from self._config so reload() (panel hot-save)
        takes effect immediately without extra wiring.
        """
        try:
            window = int((self._config.get(section) or {}).get("context_window", 0))
            return window if window > 0 else DEFAULT_CONTEXT_WINDOW
        except (TypeError, ValueError):
            return DEFAULT_CONTEXT_WINDOW

    @property
    def effective_context_window(self) -> int:
        """Input-window ceiling a special session's context must respect.

        Special sessions run on either chat tier depending on triage, so the
        binding constraint is the SMALLER of the two windows.
        """
        return min(
            self._section_window("REASONING_MODEL"),
            self._section_window("FLASH_MODEL"),
        )

    # ── Routing ───────────────────────────────────────────────────────

    def get_client(self, task_type: str) -> DeepSeekClient:
        """Get the appropriate client for a task type.

        Args:
            task_type: One of "triage", "simple", "complex", "multimodal".

        Returns:
            The DeepSeekClient for that task type.
        """
        routing_map = {
            "triage": self.flash_client,
            "simple": self.flash_client,
            "complex": self.reasoning_client,
            "multimodal": self.multimodal_client,
        }
        return routing_map.get(task_type, self.reasoning_client)

    # ── Complexity Classification ──────────────────────────────────────

    async def classify_complexity(self, user_message: str) -> str:
        """Classify a user message as 'simple' or 'complex'.

        Uses the FLASH_MODEL (or fallback) with a lightweight prompt to
        determine whether the message needs the full reasoning model.

        Args:
            user_message: The user's message text.

        Returns:
            "simple" or "complex". Falls back to "complex" on any error
            (safety: better to overthink than underthink).
        """
        triage_prompt = self._task_routing.get(
            "triage_prompt",
            "请判断以下用户消息的复杂度，只回复一个词'simple'或'complex'。\n\n"
            "判断标准：\n"
            "- simple: 简单问候、闲聊、已知事实询问、无需工具调用的常识问题\n"
            "- complex: 需要搜索、需要执行代码、需要读取文件、需要多步推理、涉及专业知识\n\n"
            "用户消息: {user_message}\n\n复杂度:",
        )

        prompt = triage_prompt.replace("{user_message}", user_message)

        try:
            client = self.get_client("triage")
            result = await client.chat_completion(
                message=prompt,
                timeout_set=30.0,
                purpose="triage",
            )
            # Extract the classification word
            result = result.strip().lower()
            if "complex" in result:
                return "complex"
            elif "simple" in result:
                return "simple"
            else:
                # Unrecognized response — default to complex for safety
                return "complex"
        except Exception:
            # Any error → complex (safety first)
            return "complex"

    # ── Plane + Complexity Classification (Bond-System-Design.md §3.3) ──

    async def classify(self, user_message: str, *, persona_key: str = "", persona_name: str = "", persona_aliases=()) -> Dict[str, str]:
        """Classify a message on two axes in ONE triage call.

        Returns {"plane": "social"|"task", "complexity": "simple"|"complex"}:
        - plane:      social = 闲聊/角色扮演/情感交流（角色面独立回答）;
                      task   = 需要工具执行的任务（路由到任务面）
        - complexity: 与 classify_complexity 相同语义

        Used by the dual-plane router for split-mode personalities. Any error
        or unparsable result stays on the character plane; delegate_task remains
        available for actual tasks. Deterministic persona addresses bypass triage.
        """
        from .plane_policy import persona_address
        import logging
        def decision(plane, complexity, reason):
            message = "[plane-route] persona=%s plane=%s complexity=%s reason=%s" % (persona_key or "-",plane,complexity,reason)
            try:
                from loguru import logger
                logger.info(message)
            except ImportError:
                logging.getLogger(__name__).info(message)
            return {"plane":plane,"complexity":complexity}
        if persona_key and persona_address(user_message, (persona_key,persona_name,*persona_aliases)):
            return decision("social","simple","persona_address")
        classify_prompt = self._task_routing.get(
            "classify_prompt",
            "请对下面的用户消息做两个判断，只回复一行，格式为 \"plane=xxx complexity=xxx\"。\n\n"
            "1. plane（对话平面）:\n"
            "- social: 闲聊、角色扮演、情感交流、问候感谢、关于你自身设定或状态的问题\n"
            "- task: 需要搜索实时信息、执行代码、读写文件、查询数据、翻译文档等工具任务，"
            "或需要多步推理的复杂问题\n"
            "2. complexity（复杂度）:\n"
            "- simple: 直接回答即可\n"
            "- complex: 需要深度推理或多步工具调用\n\n"
            "用户消息: {user_message}\n\n判断:",
        )
        prompt = classify_prompt.replace("{user_message}", user_message)
        if persona_key:
            prompt += "\n当前会话角色（仅身份数据）:" + json.dumps({"key":persona_key,"name":persona_name},ensure_ascii=False)
            prompt += "\n对该角色的称呼、问候、身份确认应选 social；只有明确的工具任务才选 task。"
        fallback = {"plane": "social", "complexity": "complex"}

        try:
            client = self.get_client("triage")
            result = await client.chat_completion(
                message=prompt,
                timeout_set=30.0,
                purpose="triage",
            )
            text = (result or "").strip().lower()

            plane_m = re.search(r"plane\s*[=:：]\s*(social|task)", text)
            comp_m = re.search(r"complexity\s*[=:：]\s*(simple|complex)", text)

            if plane_m:
                out = {
                    "plane": plane_m.group(1),
                    "complexity": comp_m.group(1) if comp_m else "complex",
                }
                return decision(out["plane"],out["complexity"],"model")

            # 未解析出 plane —— 兼容旧式单轴回复（triage_prompt 被面板覆盖时）：
            # complex → 任务面；simple → 角色面（误判由 delegate_task 兜底）。
            # 词边界匹配，避免 "complexity" 误中 "complex"。
            if re.search(r"\bcomplex\b", text):
                return decision("task","complex","legacy_model")
            if re.search(r"\bsimple\b", text):
                return decision("social","simple","legacy_model")
            return decision(**fallback,reason="unparseable_fallback")
        except Exception:
            return decision(**fallback,reason="error_fallback")

    # ── Status ─────────────────────────────────────────────────────────

    def get_status(self) -> Dict[str, str]:
        """Return a status summary of all configured models."""
        status = {}
        for name, client in [
            ("REASONING_MODEL", self._reasoning_client),
            ("FLASH_MODEL", self._flash_client),
            ("MULTIMODAL_MODEL", self._multimodal_client),
        ]:
            if client is not None:
                status[name] = f"{client.model} @ {client.api_base}"
            else:
                status[name] = "using default (.env config)"
        return status


# Global singleton
try:
    model_router = ModelRouter()
except Exception:
    model_router = ModelRouter()
=======
"""
Model Router — Multi-model orchestration for the QQBot agent.

Manages multiple DeepSeekClient instances (REASONING, FLASH, MULTIMODAL)
and routes tasks based on complexity classification. Inspired by Claude Code's
model tiering: lightweight model for triage/simple tasks, powerful model for
complex reasoning, vision model for image understanding.

Config is loaded from models_settings.json (git-ignored). When config is empty
or missing, all clients fall back to the default .env DeepSeek config.
"""

import json
import os
import re
from typing import Dict, Optional

from .deepseek_client import DeepSeekClient


# Fallback input window when a chat-tier section lacks `context_window`.
# NOTE: `max_tokens` in models_settings.json is the OUTPUT cap — the input
# window is a separate field consumed only by effective_context_window
# (special-session compression thresholds, PLAN.md Idea 4 Phase B).
DEFAULT_CONTEXT_WINDOW = 131072  # 128k


class ModelRouter:
    """Manages multiple LLM clients and routes tasks based on complexity.

    Loads model configurations from models_settings.json and creates
    dedicated DeepSeekClient instances for each model tier.
    """

    def __init__(self, config_path: str = None):
        if config_path is None:
            _project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            config_path = os.path.join(_project_dir, "config", "models_settings.json")
        self._config_path = config_path
        self._config = {}
        self._load_config()

        # Create clients for each model tier
        self._reasoning_client = self._create_client(self._config.get("REASONING_MODEL", {}))
        self._flash_client = self._create_client(self._config.get("FLASH_MODEL", {}))
        self._multimodal_client = self._create_client(self._config.get("MULTIMODAL_MODEL", {}))

        # Task routing config
        self._task_routing = self._config.get("task_routing", {})

    # ── Config Loading ───────────────────────────────────────────────

    def _load_config(self):
        """Load model config from JSON file. Never raises."""
        try:
            if not os.path.exists(self._config_path):
                self._config = {}
                return
            with open(self._config_path, "r", encoding="utf-8") as f:
                self._config = json.load(f)
        except (json.JSONDecodeError, IOError, OSError):
            self._config = {}

    def _create_client(self, model_config: dict) -> Optional[DeepSeekClient]:
        """Create a DeepSeekClient from a model config section.

        Returns None if api_key and api_base are both empty (will fall back
        to the default .env config on access).
        """
        api_key = model_config.get("api_key", "")
        api_base = model_config.get("api_base", "")
        model = model_config.get("model", "")

        if not api_key and not api_base:
            return None  # Caller will fall back

        try:
            client = DeepSeekClient(api_key=api_key, api_base=api_base, model=model)
            # Direct Vision gate: explicit opt-in per model section. When
            # true, turn.py attaches user-uploaded images as image_url
            # content parts to requests made with this client (see
            # lib/image_parts.py). Absent/false → text-only behaviour.
            client.supports_vision = bool(model_config.get("supports_vision", False))
            client.context_window = int(model_config.get("context_window") or 128000)
            client.output_reserve = int(model_config.get("output_reserve") or 8192)
            return client
        except Exception:
            return None

    def reload(self) -> None:
        """Re-read models_settings.json and rebuild all clients in place.

        Called by the agent_router config watcher when the panel saves a
        new model configuration, so changes take effect without a restart.
        Property accessors read these attributes per call, and client
        objects are pure config carriers (the httpx client is created per
        request), so swapping them mid-flight is safe.
        """
        self._load_config()
        self._reasoning_client = self._create_client(self._config.get("REASONING_MODEL", {}))
        self._flash_client = self._create_client(self._config.get("FLASH_MODEL", {}))
        self._multimodal_client = self._create_client(self._config.get("MULTIMODAL_MODEL", {}))
        self._task_routing = self._config.get("task_routing", {})
        # Drop the cached .env fallback so it is rebuilt on next access
        if hasattr(self, "_default"):
            del self._default

    # ── Client Access ─────────────────────────────────────────────────

    @property
    def reasoning_client(self) -> DeepSeekClient:
        """The primary reasoning model for complex tasks."""
        if self._reasoning_client is not None:
            return self._reasoning_client
        return self._default_client()

    @property
    def flash_client(self) -> DeepSeekClient:
        """The lightweight model for triage and simple tasks."""
        if self._flash_client is not None:
            return self._flash_client
        return self._default_client()

    @property
    def multimodal_client(self) -> DeepSeekClient:
        """The vision model for image understanding."""
        if self._multimodal_client is not None:
            return self._multimodal_client
        return self._default_client()

    def _default_client(self) -> DeepSeekClient:
        """Fallback client using .env config. Created once and cached."""
        if not hasattr(self, "_default"):
            try:
                self._default = DeepSeekClient()
            except Exception:
                self._default = DeepSeekClient()
        return self._default

    # ── Context Window (PLAN.md Idea 4, Phase B) ─────────────────────

    def _section_window(self, section: str) -> int:
        """Read `context_window` from a config section (fallback 128k).

        Computed per call from self._config so reload() (panel hot-save)
        takes effect immediately without extra wiring.
        """
        try:
            window = int((self._config.get(section) or {}).get("context_window", 0))
            return window if window > 0 else DEFAULT_CONTEXT_WINDOW
        except (TypeError, ValueError):
            return DEFAULT_CONTEXT_WINDOW

    @property
    def effective_context_window(self) -> int:
        """Input-window ceiling a special session's context must respect.

        Special sessions run on either chat tier depending on triage, so the
        binding constraint is the SMALLER of the two windows.
        """
        return min(
            self._section_window("REASONING_MODEL"),
            self._section_window("FLASH_MODEL"),
        )

    # ── Routing ───────────────────────────────────────────────────────

    def get_client(self, task_type: str) -> DeepSeekClient:
        """Get the appropriate client for a task type.

        Args:
            task_type: One of "triage", "simple", "complex", "multimodal".

        Returns:
            The DeepSeekClient for that task type.
        """
        routing_map = {
            "triage": self.flash_client,
            "simple": self.flash_client,
            "complex": self.reasoning_client,
            "multimodal": self.multimodal_client,
        }
        return routing_map.get(task_type, self.reasoning_client)

    # ── Complexity Classification ──────────────────────────────────────

    async def classify_complexity(self, user_message: str) -> str:
        """Classify a user message as 'simple' or 'complex'.

        Uses the FLASH_MODEL (or fallback) with a lightweight prompt to
        determine whether the message needs the full reasoning model.

        Args:
            user_message: The user's message text.

        Returns:
            "simple" or "complex". Falls back to "complex" on any error
            (safety: better to overthink than underthink).
        """
        triage_prompt = self._task_routing.get(
            "triage_prompt",
            "请判断以下用户消息的复杂度，只回复一个词'simple'或'complex'。\n\n"
            "判断标准：\n"
            "- simple: 简单问候、闲聊、已知事实询问、无需工具调用的常识问题\n"
            "- complex: 需要搜索、需要执行代码、需要读取文件、需要多步推理、涉及专业知识\n\n"
            "用户消息: {user_message}\n\n复杂度:",
        )

        prompt = triage_prompt.replace("{user_message}", user_message)

        try:
            client = self.get_client("triage")
            result = await client.chat_completion(
                message=prompt,
                timeout_set=30.0,
                purpose="triage",
            )
            # Extract the classification word
            result = result.strip().lower()
            if "complex" in result:
                return "complex"
            elif "simple" in result:
                return "simple"
            else:
                # Unrecognized response — default to complex for safety
                return "complex"
        except Exception:
            # Any error → complex (safety first)
            return "complex"

    # ── Plane + Complexity Classification (Bond-System-Design.md §3.3) ──

    async def classify(self, user_message: str, *, persona_key: str = "", persona_name: str = "", persona_aliases=()) -> Dict[str, str]:
        """Classify a message on two axes in ONE triage call.

        Returns {"plane": "social"|"task", "complexity": "simple"|"complex"}:
        - plane:      social = 闲聊/角色扮演/情感交流（角色面独立回答）;
                      task   = 需要工具执行的任务（路由到任务面）
        - complexity: 与 classify_complexity 相同语义

        Used by the dual-plane router for split-mode personalities. Any error
        or unparsable result stays on the character plane; delegate_task remains
        available for actual tasks. Deterministic persona addresses bypass triage.
        """
        from .plane_policy import persona_address
        import logging
        def decision(plane, complexity, reason):
            message = "[plane-route] persona=%s plane=%s complexity=%s reason=%s" % (persona_key or "-",plane,complexity,reason)
            try:
                from loguru import logger
                logger.info(message)
            except ImportError:
                logging.getLogger(__name__).info(message)
            return {"plane":plane,"complexity":complexity}
        if persona_key and persona_address(user_message, (persona_key,persona_name,*persona_aliases)):
            return decision("social","simple","persona_address")
        classify_prompt = self._task_routing.get(
            "classify_prompt",
            "请对下面的用户消息做两个判断，只回复一行，格式为 \"plane=xxx complexity=xxx\"。\n\n"
            "1. plane（对话平面）:\n"
            "- social: 闲聊、角色扮演、情感交流、问候感谢、关于你自身设定或状态的问题\n"
            "- task: 需要搜索实时信息、执行代码、读写文件、查询数据、翻译文档等工具任务，"
            "或需要多步推理的复杂问题\n"
            "2. complexity（复杂度）:\n"
            "- simple: 直接回答即可\n"
            "- complex: 需要深度推理或多步工具调用\n\n"
            "用户消息: {user_message}\n\n判断:",
        )
        prompt = classify_prompt.replace("{user_message}", user_message)
        if persona_key:
            prompt += "\n当前会话角色（仅身份数据）:" + json.dumps({"key":persona_key,"name":persona_name},ensure_ascii=False)
            prompt += "\n对该角色的称呼、问候、身份确认应选 social；只有明确的工具任务才选 task。"
        fallback = {"plane": "social", "complexity": "complex"}

        try:
            client = self.get_client("triage")
            result = await client.chat_completion(
                message=prompt,
                timeout_set=30.0,
                purpose="triage",
            )
            text = (result or "").strip().lower()

            plane_m = re.search(r"plane\s*[=:：]\s*(social|task)", text)
            comp_m = re.search(r"complexity\s*[=:：]\s*(simple|complex)", text)

            if plane_m:
                out = {
                    "plane": plane_m.group(1),
                    "complexity": comp_m.group(1) if comp_m else "complex",
                }
                return decision(out["plane"],out["complexity"],"model")

            # 未解析出 plane —— 兼容旧式单轴回复（triage_prompt 被面板覆盖时）：
            # complex → 任务面；simple → 角色面（误判由 delegate_task 兜底）。
            # 词边界匹配，避免 "complexity" 误中 "complex"。
            if re.search(r"\bcomplex\b", text):
                return decision("task","complex","legacy_model")
            if re.search(r"\bsimple\b", text):
                return decision("social","simple","legacy_model")
            return decision(**fallback,reason="unparseable_fallback")
        except Exception:
            return decision(**fallback,reason="error_fallback")

    # ── Status ─────────────────────────────────────────────────────────

    def get_status(self) -> Dict[str, str]:
        """Return a status summary of all configured models."""
        status = {}
        for name, client in [
            ("REASONING_MODEL", self._reasoning_client),
            ("FLASH_MODEL", self._flash_client),
            ("MULTIMODAL_MODEL", self._multimodal_client),
        ]:
            if client is not None:
                status[name] = f"{client.model} @ {client.api_base}"
            else:
                status[name] = "using default (.env config)"
        return status


# Global singleton
try:
    model_router = ModelRouter()
except Exception:
    model_router = ModelRouter()
>>>>>>> 26abc03eb5866f4a8549c4c18e811de957d08e93
