"""非同步 LLM 客戶端：預設使用 Google AI Studio 免費 Gemma 4 模型，
亦支援切換任何 OpenAI 相容端點（例如 OpenRouter、Ollama、Groq 等）。
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from . import db as _db

ProgressCallback = Callable[[Dict[str, Any]], Awaitable[None]]
_PROGRESS_CB: contextvars.ContextVar[Optional[ProgressCallback]] = contextvars.ContextVar(
    "llm_progress_cb", default=None
)


def set_progress_callback(cb: Optional[ProgressCallback]) -> contextvars.Token:
    """註冊目前非同步任務的本機 LLM 生成進度回呼。"""
    return _PROGRESS_CB.set(cb)


def reset_progress_callback(token: contextvars.Token) -> None:
    _PROGRESS_CB.reset(token)

DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"
DEFAULT_GEMINI_FALLBACKS = (
    "gemini-3.1-flash-lite-preview",
    "gemini-3-flash-preview",
    "gemma-4-26b-a4b-it",
    "gemma-4-31b-it",
)
DEFAULT_OPENAI_MODEL = "google/gemma-4-26b-a4b-it:free"
DEFAULT_OPENAI_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODELS = (
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
)
DEFAULT_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_NVIDIA_MODELS = (
    "qwen/qwen4-35b-a3b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
)
DEFAULT_CLOUDFLARE_MODELS = (
    "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "@cf/meta/llama-3.1-8b-instruct-fast",
)
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODELS = (
    "openrouter/free",
)
DEFAULT_CEREBRAS_BASE_URL = "https://api.cerebras.ai/v1"
DEFAULT_CEREBRAS_MODELS = (
    "qwen-3.8-27b",
    "gpt-oss-120b",
)
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

CLOUD_PROVIDERS = ("groq", "cerebras", "nvidia", "openrouter", "gemini", "cloudflare")
PROVIDER_LABELS: Dict[str, str] = {
    "groq": "Groq",
    "cerebras": "Cerebras",
    "nvidia": "NVIDIA NIM",
    "openrouter": "OpenRouter",
    "gemini": "Gemini",
    "cloudflare": "Cloudflare Workers AI",
}
_DEFAULT_POOL_LATENCY: Dict[str, float] = {
    "pool:groq": 0.5,
    "pool:cerebras": 0.4,
    "pool:nvidia": 1.4,
    "pool:openrouter": 1.6,
    "pool:gemini": 1.8,
    "pool:cloudflare": 2.0,
}
# 輪流接力（Round-Robin）棒次游標與各家接力次數統計
_RELAY_CURSOR: int = 0
_PROVIDER_CALL_COUNTS: Dict[str, int] = {}
_LAST_PROVIDER_USED: str = ""


def get_relay_order() -> List[str]:
    """回傳目前的雲端接力棒次順序（預設依速度：Groq → Cerebras → NVIDIA NIM → OpenRouter → Gemini → Cloudflare）。"""
    raw = os.environ.get("AI_RELAY_ORDER", "").strip()
    if raw:
        custom = [p.strip().lower() for p in raw.split(",") if p.strip().lower() in CLOUD_PROVIDERS]
        for p in CLOUD_PROVIDERS:
            if p not in custom:
                custom.append(p)
        if custom:
            return custom
    return list(CLOUD_PROVIDERS)

# 模型異常冷卻時間（秒）：503 暫停 3 分鐘、逾時暫停 1 分鐘、RPM 429 暫停 2 分鐘、每日 RPD 429 暫停 30 分鐘
MODEL_COOLDOWN_SECONDS = 180.0
TIMEOUT_COOLDOWN_SECONDS = 60.0
DAILY_QUOTA_COOLDOWN_SECONDS = 1800.0
_MODEL_COOLDOWN_UNTIL: Dict[str, float] = {}
_PROVIDER_LAST_ERROR: Dict[str, str] = {}
# 各雲端通道滾動延遲（秒），用於自動讓目前較快的通道先發車
_ROUTE_EWMA_LATENCY: Dict[str, float] = {}

# 共用 Keep-Alive HTTP Client（依 event loop 分離，省去每次重新 TCP/TLS 握手）
_CLIENT_CACHE: Dict[int, httpx.AsyncClient] = {}


def _get_http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    key = id(loop)
    client = _CLIENT_CACHE.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=30, max_keepalive_connections=15, keepalive_expiry=120.0),
        )
        _CLIENT_CACHE[key] = client
    return client


def _record_route_latency(route: str, seconds: float) -> None:
    prev = _ROUTE_EWMA_LATENCY.get(route)
    _ROUTE_EWMA_LATENCY[route] = seconds if prev is None else (prev * 0.6 + seconds * 0.4)


def _get_route_latency(route: str, default: float = 2.0) -> float:
    return _ROUTE_EWMA_LATENCY.get(route, default)


def _is_slow_gemma_model(model_name: str) -> bool:
    return model_name.lower().startswith("gemma-")


def _order_candidate_models(models: List[str]) -> List[str]:
    """將未在冷卻中的健康模型排前面，冷卻中的模型墊後（若全數冷卻則依冷卻結束順序嘗試）。"""
    now = time.monotonic()
    healthy = [m for m in models if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) <= now]
    cooling = sorted(
        [m for m in models if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) > now],
        key=lambda m: _MODEL_COOLDOWN_UNTIL.get(m, 0.0),
    )
    return healthy + cooling


def _has_any_healthy_model(models: List[str]) -> bool:
    now = time.monotonic()
    return any(_MODEL_COOLDOWN_UNTIL.get(m, 0.0) <= now for m in models)


def _mark_model_cooldown(model: str, seconds: float = MODEL_COOLDOWN_SECONDS) -> None:
    _MODEL_COOLDOWN_UNTIL[model] = time.monotonic() + seconds

# 避免意外洩漏思考標籤（如 OpenRouter 或其他相容端點回傳 <thought>...</thought>）
_THOUGHT_TAG_RE = re.compile(
    r"<(?:thought|think)>.*?</(?:thought|think)>",
    re.DOTALL | re.IGNORECASE,
)


class LLMError(RuntimeError):
    """LLM 呼叫失敗時拋出的人類可讀錯誤。"""


def _parse_model_list(env_name: str, defaults: tuple[str, ...]) -> List[str]:
    raw = os.environ.get(env_name, "").strip()
    if raw:
        items = [m.strip() for m in raw.split(",") if m.strip()]
        if items:
            return items
    return list(defaults)


def get_llm_config() -> Dict[str, Any]:
    """讀取目前環境變數設定的所有 AI 供應商、金鑰與模型。"""
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    groq_models = _parse_model_list("GROQ_MODELS", DEFAULT_GROQ_MODELS)

    nvidia_key = os.environ.get("NVIDIA_API_KEY", "").strip()
    nvidia_base = (
        os.environ.get("NVIDIA_BASE_URL", "").strip()
        or DEFAULT_NVIDIA_BASE_URL
    ).rstrip("/")
    nvidia_models = _parse_model_list("NVIDIA_MODELS", DEFAULT_NVIDIA_MODELS)

    cf_token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    cf_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    cf_base = (
        f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/v1"
        if cf_account
        else ""
    )
    cf_models = _parse_model_list("CLOUDFLARE_MODELS", DEFAULT_CLOUDFLARE_MODELS)

    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    openrouter_models = _parse_model_list("OPENROUTER_MODELS", DEFAULT_OPENROUTER_MODELS)

    cerebras_key = os.environ.get("CEREBRAS_API_KEY", "").strip()
    cerebras_base = (
        os.environ.get("CEREBRAS_BASE_URL", "").strip()
        or DEFAULT_CEREBRAS_BASE_URL
    ).rstrip("/")
    cerebras_models = _parse_model_list("CEREBRAS_MODELS", DEFAULT_CEREBRAS_MODELS)

    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    openai_base = (
        os.environ.get("OPENAI_BASE_URL", "").strip()
        or DEFAULT_OPENAI_BASE_URL
    ).rstrip("/")
    provider = os.environ.get("CAIBING_AI_PROVIDER", "").strip().lower()
    model = os.environ.get("CAIBING_AI_MODEL", "").strip()

    if not provider:
        if gemini_key:
            provider = "gemini"
        elif groq_key:
            provider = "groq"
        elif nvidia_key:
            provider = "nvidia"
        elif cf_token and cf_account:
            provider = "cloudflare"
        elif openrouter_key:
            provider = "openrouter"
        elif cerebras_key:
            provider = "cerebras"
        elif openai_key:
            provider = "openai"
        else:
            provider = "gemini"

    if not model:
        if provider == "gemini":
            model = DEFAULT_GEMINI_MODEL
        elif provider == "groq":
            model = groq_models[0]
        elif provider == "nvidia":
            model = nvidia_models[0]
        elif provider == "cloudflare":
            model = cf_models[0]
        elif provider == "openrouter":
            model = openrouter_models[0]
        elif provider == "cerebras":
            model = cerebras_models[0]
        else:
            model = DEFAULT_OPENAI_MODEL

    raw_fallbacks = os.environ.get("CAIBING_AI_FALLBACK_MODELS", "").strip()
    if raw_fallbacks:
        fallbacks = [m.strip() for m in raw_fallbacks.split(",") if m.strip()]
    elif provider == "gemini":
        fallbacks = list(DEFAULT_GEMINI_FALLBACKS)
    elif provider == "nvidia":
        fallbacks = [m for m in nvidia_models if m != model]
    else:
        fallbacks = []

    return {
        "provider": provider,
        "model": model,
        "fallbacks": fallbacks,
        "gemini_key": gemini_key,
        "groq_key": groq_key,
        "groq_base": DEFAULT_GROQ_BASE_URL,
        "groq_models": groq_models,
        "nvidia_key": nvidia_key,
        "nvidia_base": nvidia_base,
        "nvidia_models": nvidia_models,
        "cloudflare_key": cf_token,
        "cloudflare_account": cf_account,
        "cloudflare_base": cf_base,
        "cloudflare_models": cf_models,
        "openrouter_key": openrouter_key,
        "openrouter_base": DEFAULT_OPENROUTER_BASE_URL,
        "openrouter_models": openrouter_models,
        "cerebras_key": cerebras_key,
        "cerebras_base": cerebras_base,
        "cerebras_models": cerebras_models,
        "openai_key": openai_key,
        "openai_base": openai_base,
    }


def _provider_has_credentials(cfg: Dict[str, Any], name: str) -> bool:
    if name == "gemini":
        return bool(cfg["gemini_key"])
    if name == "groq":
        return bool(cfg["groq_key"])
    if name == "nvidia":
        return bool(cfg["nvidia_key"])
    if name == "cloudflare":
        return bool(cfg["cloudflare_key"] and cfg["cloudflare_account"])
    if name == "openrouter":
        return bool(cfg["openrouter_key"])
    if name == "cerebras":
        return bool(cfg["cerebras_key"])
    return False


def is_configured() -> bool:
    cfg = get_llm_config()
    return any(_provider_has_credentials(cfg, p) for p in CLOUD_PROVIDERS) or bool(cfg["openai_key"])


def get_providers_status() -> List[Dict[str, Any]]:
    """回傳所有雲端供應商的即時狀態（接力棒次、金鑰、啟用開關、模型、EWMA 延遲、冷卻狀態、接力次數），供 /ai_status 顯示。"""
    cfg = get_llm_config()
    disabled = _db.get_disabled_providers()
    now = time.monotonic()
    order = get_relay_order()
    items: List[Dict[str, Any]] = []

    # 計算「下一棒」是誰（從 _RELAY_CURSOR 開始找第一個有金鑰＋啟用＋健康模型的供應商）
    rotated = order[_RELAY_CURSOR % len(order) :] + order[: _RELAY_CURSOR % len(order)]
    next_baton: Optional[str] = None
    for cand in rotated:
        if not _provider_has_credentials(cfg, cand) or cand in disabled:
            continue
        if cand == "gemini":
            all_g = [cfg["model"]] + [m for m in cfg["fallbacks"] if m and m != cfg["model"]]
            fast_g = [m for m in all_g if not _is_slow_gemma_model(m)]
            if fast_g and _has_any_healthy_model(fast_g):
                next_baton = cand
                break
        elif cand == "groq" and _has_any_healthy_model([f"groq:{m}" for m in cfg["groq_models"]]):
            next_baton = cand
            break
        elif cand == "nvidia" and _has_any_healthy_model([f"nim:{m}" for m in cfg["nvidia_models"]]):
            next_baton = cand
            break
        elif cand == "openrouter" and _has_any_healthy_model([f"openrouter:{m}" for m in cfg["openrouter_models"]]):
            next_baton = cand
            break
        elif cand == "cloudflare" and _has_any_healthy_model([f"cloudflare:{m}" for m in cfg["cloudflare_models"]]):
            next_baton = cand
            break
        elif cand == "cerebras" and _has_any_healthy_model([f"cerebras:{m}" for m in cfg["cerebras_models"]]):
            next_baton = cand
            break

    for idx, name in enumerate(order, 1):
        configured = _provider_has_credentials(cfg, name)
        enabled = name not in disabled
        if name == "gemini":
            models = [cfg["model"]] + [m for m in cfg["fallbacks"] if m and m != cfg["model"]]
            cooldown_keys = models
        elif name == "groq":
            models = cfg["groq_models"]
            cooldown_keys = [f"groq:{m}" for m in models]
        elif name == "nvidia":
            models = cfg["nvidia_models"]
            cooldown_keys = [f"nim:{m}" for m in models]
        elif name == "cloudflare":
            models = cfg["cloudflare_models"]
            cooldown_keys = [f"cloudflare:{m}" for m in models]
        elif name == "cerebras":
            models = cfg["cerebras_models"]
            cooldown_keys = [f"cerebras:{m}" for m in models]
        else:
            models = cfg["openrouter_models"]
            cooldown_keys = [f"openrouter:{m}" for m in models]

        healthy_cnt = sum(1 for k in cooldown_keys if _MODEL_COOLDOWN_UNTIL.get(k, 0.0) <= now)
        # 若全數冷卻中，計算最快恢復剩餘秒數
        soonest_wait = 0
        if healthy_cnt == 0 and cooldown_keys:
            rem = min(max(0.0, _MODEL_COOLDOWN_UNTIL.get(k, 0.0) - now) for k in cooldown_keys)
            soonest_wait = int(rem)
        ewma = _ROUTE_EWMA_LATENCY.get(f"pool:{name}")
        items.append(
            {
                "order": idx,
                "name": name,
                "label": PROVIDER_LABELS[name],
                "configured": configured,
                "enabled": enabled,
                "models": models,
                "healthy_models": healthy_cnt,
                "total_models": len(models),
                "ewma_sec": ewma,
                "calls": _PROVIDER_CALL_COUNTS.get(name, 0),
                "is_next": name == next_baton,
                "is_last": name == _LAST_PROVIDER_USED,
                "cooldown_left_sec": soonest_wait,
                "last_error": _PROVIDER_LAST_ERROR.get(name, ""),
            }
        )
    return items


def is_gemini_all_cooling() -> bool:
    """檢查是否所有已啟用的快速雲端供應商都在冷卻期。"""
    cfg = get_llm_config()
    disabled = _db.get_disabled_providers()
    cloud_keys: List[str] = []
    if cfg["gemini_key"] and "gemini" not in disabled:
        candidates = [cfg["model"]] + [m for m in cfg["fallbacks"] if m and m != cfg["model"]]
        cloud_keys.extend(candidates)
    if cfg["groq_key"] and "groq" not in disabled:
        cloud_keys.extend(f"groq:{m}" for m in cfg["groq_models"])
    if cfg["nvidia_key"] and "nvidia" not in disabled:
        cloud_keys.extend(f"nim:{m}" for m in cfg["nvidia_models"])
    if cfg["cloudflare_key"] and cfg["cloudflare_account"] and "cloudflare" not in disabled:
        cloud_keys.extend(f"cloudflare:{m}" for m in cfg["cloudflare_models"])
    if cfg["openrouter_key"] and "openrouter" not in disabled:
        cloud_keys.extend(f"openrouter:{m}" for m in cfg["openrouter_models"])
    if cfg["cerebras_key"] and "cerebras" not in disabled:
        cloud_keys.extend(f"cerebras:{m}" for m in cfg["cerebras_models"])
    if not cloud_keys:
        return False
    return not _has_any_healthy_model(cloud_keys)


def strip_thoughts(text: str) -> str:
    cleaned = _THOUGHT_TAG_RE.sub("", text or "")
    return cleaned.strip()


def _extract_gemini_text(payload: Dict[str, Any]) -> str:
    """從 Gemini / Gemma 4 REST 回應提取最終文字，嚴格過濾 thought: true 推理片段。"""
    candidates = payload.get("candidates") or []
    if not candidates:
        block_reason = (payload.get("promptFeedback") or {}).get("blockReason")
        if block_reason:
            raise LLMError(f"AI 回應遭到安全過濾（{block_reason}），請換個問法。")
        raise LLMError("AI 沒有回傳任何內容，請再試一次。")

    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    visible_chunks: List[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        # Gemma 4 思考模式會回傳 {"text": "...", "thought": true}，絕對不能洩漏給玩家
        if part.get("thought") is True:
            continue
        text = part.get("text")
        if isinstance(text, str) and text:
            visible_chunks.append(text)

    result = strip_thoughts("".join(visible_chunks))
    if not result:
        raise LLMError("AI 回覆為空，請再試一次。")
    return result


async def _call_gemini(
    messages: List[Dict[str, str]],
    *,
    system_prompt: str,
    model: str,
    fallbacks: List[str],
    api_key: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    thinking_level: Optional[str],
    timeout: float,
) -> str:
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    contents: List[Dict[str, Any]] = []
    for msg in messages:
        role = "model" if msg["role"] == "assistant" else "user"
        text = msg.get("content", "")
        if not text:
            continue
        # 合併連續相同角色，符合 Gemini API 規範
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].append({"text": text})
        else:
            contents.append({"role": role, "parts": [{"text": text}]})

    if not contents:
        contents = [{"role": "user", "parts": [{"text": "請開始。"}]}]

    raw_candidates: List[str] = [model] + [m for m in fallbacks if m and m != model]
    candidate_models = _order_candidate_models(raw_candidates)
    last_error = "AI 請求失敗，請稍後再試。"

    client = _get_http_client()
    for idx, cur_model in enumerate(candidate_models):
        url = f"{GEMINI_API_BASE}/{cur_model}:generateContent"
        gen_config: Dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if json_mode:
            gen_config["responseMimeType"] = "application/json"
        if thinking_level and (
            cur_model.startswith("gemma-4")
            or "flash-lite" in cur_model
            or cur_model.startswith("gemini-3-flash")
        ):
            gen_config["thinkingConfig"] = {"thinkingLevel": thinking_level}

        body: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_config,
        }
        if system_prompt:
            body["system_instruction"] = {"parts": [{"text": system_prompt}]}

        has_next = idx + 1 < len(candidate_models)
        base_cap = 16.0 if max_tokens > 600 else 7.5
        req_timeout = min(timeout, base_cap) if has_next else min(timeout, base_cap + 6.0)
        max_attempts = 1 if has_next else 2
        for attempt in range(max_attempts):
            try:
                t_req = time.monotonic()
                resp = await client.post(url, headers=headers, json=body, timeout=req_timeout)
            except httpx.TimeoutException as exc:
                last_error = "AI 回應逾時，請稍後再試一次。"
                _mark_model_cooldown(cur_model, 120.0)
                if has_next:
                    break
                if attempt + 1 < max_attempts:
                    await asyncio.sleep(0.5)
                    continue
                raise LLMError(last_error) from exc
            except httpx.HTTPError as exc:
                raise LLMError(f"無法連線到 Gemini API：{exc}") from exc

            if resp.status_code == 400 and "thinkingConfig" in gen_config:
                gen_config.pop("thinkingConfig", None)
                continue

            if resp.status_code == 400 and "responseMimeType" in gen_config:
                gen_config.pop("responseMimeType", None)
                continue

            if resp.status_code in (401, 403):
                raise LLMError("GEMINI_API_KEY 無效或沒有權限，請管理員檢查設定。")

            if resp.status_code == 429:
                err_txt = resp.text.lower()
                is_daily = ("per day" in err_txt) or ("perday" in err_txt)
                if is_daily:
                    last_error = "今日免費 Gemini 單日額度已用完（約台灣時間下午 4 點重置），已嘗試備援模型仍忙碌中。"
                    _mark_model_cooldown(cur_model, DAILY_QUOTA_COOLDOWN_SECONDS)
                else:
                    last_error = "目前免費 AI 額度忙碌中（速率限制），請稍候幾秒再試。"
                    _mark_model_cooldown(cur_model, 120.0)
                if has_next:
                    break
                if attempt + 1 < max_attempts and not is_daily:
                    await asyncio.sleep(1.0)
                    continue
                raise LLMError(last_error)

            if resp.status_code >= 500 or resp.status_code == 404:
                last_error = f"AI 服務暫時忙碌（HTTP {resp.status_code}），請稍後再試。"
                _mark_model_cooldown(cur_model, MODEL_COOLDOWN_SECONDS)
                if has_next:
                    break
                if attempt + 1 < max_attempts:
                    await asyncio.sleep(0.6)
                    continue
                raise LLMError(last_error)

            if resp.status_code >= 400:
                detail = ""
                try:
                    detail = (resp.json().get("error") or {}).get("message", "")
                except Exception:
                    detail = resp.text[:200]
                raise LLMError(f"AI 請求失敗（HTTP {resp.status_code}）：{detail}")

            _MODEL_COOLDOWN_UNTIL.pop(cur_model, None)
            _record_route_latency(f"gemini:{cur_model}", time.monotonic() - t_req)
            return _extract_gemini_text(resp.json())

    raise LLMError(last_error)


async def _call_openai_compat(
    messages: List[Dict[str, str]],
    *,
    system_prompt: str,
    model: str,
    api_key: str,
    base_url: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    timeout: float,
    emit_progress: bool = True,
    disable_thinking_kwargs: bool = True,
    extra_headers: Optional[Dict[str, str]] = None,
    extra_body: Optional[Dict[str, Any]] = None,
    fast_fail: bool = False,
) -> str:
    url = f"{base_url}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "AdminBot/1.0",
    }
    if extra_headers:
        headers.update(extra_headers)

    full_messages: List[Dict[str, str]] = []
    if system_prompt:
        full_messages.append({"role": "system", "content": system_prompt})
    for msg in messages:
        if msg.get("content"):
            full_messages.append({"role": msg["role"], "content": msg["content"]})

    body: Dict[str, Any] = {
        "model": model,
        "messages": full_messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if disable_thinking_kwargs:
        # 強制關閉推理／思考模式（支援 NVIDIA NIM / llama.cpp / Qwen 等），大幅加快回應速度
        body["chat_template_kwargs"] = {"enable_thinking": False}
    if extra_body:
        body.update(extra_body)
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    progress_cb = _PROGRESS_CB.get() if emit_progress else None
    use_stream = progress_cb is not None
    if use_stream:
        body["stream"] = True

    client = _get_http_client()
    for attempt in range(2):
        t_start = time.monotonic()
        if use_stream and progress_cb is not None:
            try:
                await progress_cb(
                    {
                        "stage": "prompt",
                        "model": model,
                        "max_tokens": max_tokens,
                        "tokens": 0,
                        "chars": 0,
                        "elapsed": 0.0,
                        "tps": 0.0,
                    }
                )
            except Exception:
                pass
            try:
                async with client.stream(
                    "POST", url, headers=headers, json=body, timeout=timeout
                ) as resp:
                    if resp.status_code == 400:
                        if "chat_template_kwargs" in body:
                            body.pop("chat_template_kwargs", None)
                            continue
                        if "response_format" in body:
                            body.pop("response_format", None)
                            continue
                    if resp.status_code == 429:
                        if attempt == 0:
                            await asyncio.sleep(1.5)
                            continue
                        raise LLMError("目前免費 AI 額度忙碌中（速率限制），請稍候幾秒再試。")
                    if resp.status_code in (401, 403):
                        raise LLMError("OPENAI_API_KEY 無效或沒有權限，請管理員檢查設定。")
                    if resp.status_code >= 500:
                        if attempt == 0:
                            await asyncio.sleep(1.0)
                            continue
                        raise LLMError(f"AI 服務暫時異常（HTTP {resp.status_code}），請稍後再試。")
                    if resp.status_code >= 400:
                        raw_err = (await resp.aread()).decode("utf-8", errors="ignore")
                        detail = raw_err[:200]
                        try:
                            detail = (json.loads(raw_err).get("error") or {}).get("message", detail)
                        except Exception:
                            pass
                        raise LLMError(f"AI 請求失敗（HTTP {resp.status_code}）：{detail}")

                    chunks: List[str] = []
                    token_count = 0
                    char_count = 0
                    t_first_tok: Optional[float] = None
                    last_emit = 0.0

                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        payload_str = line[5:].strip()
                        if not payload_str or payload_str == "[DONE]":
                            break
                        try:
                            evt = json.loads(payload_str)
                        except json.JSONDecodeError:
                            continue
                        choices = evt.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content")
                        if not piece:
                            continue
                        now = time.monotonic()
                        if t_first_tok is None:
                            t_first_tok = now
                        chunks.append(piece)
                        token_count += 1
                        char_count += len(piece)
                        if now - last_emit >= 0.35 or token_count == 1:
                            last_emit = now
                            gen_dt = max(now - t_first_tok, 0.05)
                            try:
                                await progress_cb(
                                    {
                                        "stage": "generating",
                                        "model": model,
                                        "max_tokens": max_tokens,
                                        "tokens": token_count,
                                        "chars": char_count,
                                        "elapsed": now - t_start,
                                        "tps": token_count / gen_dt if token_count >= 2 else 0.0,
                                    }
                                )
                            except Exception:
                                pass

                    result = strip_thoughts("".join(chunks))
                    try:
                        now = time.monotonic()
                        gen_dt = max((now - t_first_tok) if t_first_tok else 0.05, 0.05)
                        await progress_cb(
                            {
                                "stage": "done",
                                "model": model,
                                "max_tokens": max_tokens,
                                "tokens": token_count,
                                "chars": char_count,
                                "elapsed": now - t_start,
                                "tps": token_count / gen_dt if token_count >= 2 else 0.0,
                            }
                        )
                    except Exception:
                        pass
                    if not result:
                        raise LLMError("AI 回覆為空，請再試一次。")
                    return result
            except httpx.TimeoutException as exc:
                if attempt == 0 and timeout < 90.0:
                    await asyncio.sleep(0.5)
                    continue
                raise LLMError("AI 回應逾時，請稍後再試一次。") from exc
            except httpx.HTTPError as exc:
                raise LLMError(f"無法連線到 AI 服務：{exc}") from exc

        try:
            resp = await client.post(url, headers=headers, json=body, timeout=timeout)
        except httpx.TimeoutException as exc:
            if not fast_fail and attempt == 0 and timeout < 90.0:
                await asyncio.sleep(0.5)
                continue
            raise LLMError("AI 回應逾時，請稍後再試一次。") from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"無法連線到 AI 服務：{exc}") from exc

        if resp.status_code == 400:
            if "chat_template_kwargs" in body:
                body.pop("chat_template_kwargs", None)
                continue
            if "disable_reasoning" in body:
                body.pop("disable_reasoning", None)
                continue
            if "reasoning_effort" in body:
                body.pop("reasoning_effort", None)
                continue
            if "reasoning" in body:
                body.pop("reasoning", None)
                continue
            if "response_format" in body:
                body.pop("response_format", None)
                continue

        if resp.status_code == 429:
            err_txt = resp.text[:260]
            err_low = err_txt.lower()
            if not fast_fail and attempt == 0:
                await asyncio.sleep(1.5)
                continue
            if (
                "freeusagelimit" in err_low
                or "10,000 neurons" in err_low
                or "daily free allocation" in err_low
            ):
                raise LLMError(f"帳號單日免費額度已用完（HTTP 429）：{err_txt[:120]}")
            if "per day" in err_low or "(rpd)" in err_low or "daily" in err_low:
                raise LLMError(f"模型單日額度已用完（HTTP 429）：{err_txt[:120]}")
            raise LLMError("目前免費 AI 額度忙碌中（速率限制 429），請稍候幾秒再試。")

        if resp.status_code in (401, 403):
            raise LLMError(f"API 金鑰無效或無權限（HTTP {resp.status_code}），請管理員檢查設定。")

        if resp.status_code >= 500:
            if not fast_fail and attempt == 0:
                await asyncio.sleep(1.0)
                continue
            raise LLMError(f"AI 服務暫時異常（HTTP {resp.status_code}），請稍後再試。")

        if resp.status_code >= 400:
            detail = ""
            try:
                detail = (resp.json().get("error") or {}).get("message", "")
            except Exception:
                detail = resp.text[:200]
            raise LLMError(f"AI 請求失敗（HTTP {resp.status_code}）：{detail}")

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise LLMError("AI 沒有回傳任何內容，請再試一次。")
        content = (choices[0].get("message") or {}).get("content") or ""
        result = strip_thoughts(content)
        if not result:
            raise LLMError("AI 回覆為空，請再試一次。")
        return result

    raise LLMError("AI 請求失敗，請稍後再試。")


async def _hedged_race(
    primary_coro_factory: Callable[[], Awaitable[str]],
    secondary_coro_factory: Callable[[], Awaitable[str]],
    *,
    hedge_delay: float,
) -> str:
    """階梯式競速（Hedged Request）：
    先發起 primary；若 primary 在 hedge_delay 秒內秒回則不消耗 secondary 額度；
    若 primary 失敗或卡住超過 hedge_delay 秒，立即並發啟動 secondary，誰先回來就用誰並取消慢的那邊！
    """
    primary_task = asyncio.create_task(primary_coro_factory())
    secondary_task: Optional[asyncio.Task] = None
    last_err: Optional[Exception] = None

    try:
        done, _ = await asyncio.wait({primary_task}, timeout=hedge_delay)
        if primary_task in done:
            try:
                return primary_task.result()
            except Exception as exc:
                last_err = exc
                # primary 快速失敗，立即直接跑 secondary
                return await secondary_coro_factory()

        # primary 超過 hedge_delay 仍未回，並發啟動 secondary 競速！
        secondary_task = asyncio.create_task(secondary_coro_factory())
        pending = {primary_task, secondary_task}
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                try:
                    result = task.result()
                    for other in pending:
                        other.cancel()
                    return result
                except Exception as exc:
                    last_err = exc

        if isinstance(last_err, LLMError):
            raise last_err
        raise LLMError(str(last_err) if last_err else "AI 請求失敗，請稍後再試。")
    finally:
        for t in (primary_task, secondary_task):
            if t is not None and not t.done():
                t.cancel()


async def _call_openai_pool(
    messages: List[Dict[str, str]],
    *,
    provider_tag: str,
    system_prompt: str,
    models: List[str],
    api_key: str,
    base_url: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    timeout: float,
    disable_thinking_kwargs: bool = False,
    extra_headers: Optional[Dict[str, str]] = None,
    extra_body_fn: Optional[Callable[[str], Dict[str, Any]]] = None,
) -> str:
    """通用 OpenAI 相容雲端池（用於 Groq / NVIDIA NIM / Cloudflare Workers AI / OpenRouter / OpenCode）：
    支援多模型自動備援、低推理強度參數、內部階梯競速與獨立冷卻。
    """
    raw_candidates: List[str] = []
    for m in models:
        if m and m not in raw_candidates:
            raw_candidates.append(m)
    if not raw_candidates:
        raise LLMError(f"{provider_tag} 未設定任何可用模型。")

    prefix = f"{provider_tag}:"
    ordered_keys = _order_candidate_models([f"{prefix}{m}" for m in raw_candidates])
    candidates = [k[len(prefix):] for k in ordered_keys]

    status_name = "nvidia" if provider_tag == "nim" else provider_tag

    async def _invoke_one(cur_model: str, req_timeout: float) -> str:
        cooldown_key = f"{prefix}{cur_model}"
        t0 = time.monotonic()
        try:
            res = await _call_openai_compat(
                messages,
                system_prompt=system_prompt,
                model=cur_model,
                api_key=api_key,
                base_url=base_url,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=req_timeout,
                emit_progress=False,
                disable_thinking_kwargs=disable_thinking_kwargs,
                extra_headers=extra_headers,
                extra_body=extra_body_fn(cur_model) if extra_body_fn else None,
                fast_fail=True,
            )
            _MODEL_COOLDOWN_UNTIL.pop(cooldown_key, None)
            _PROVIDER_LAST_ERROR.pop(status_name, None)
            _record_route_latency(cooldown_key, time.monotonic() - t0)
            return res
        except LLMError as exc:
            msg = str(exc)
            if "帳號單日免費額度" in msg or "401" in msg or "403" in msg or "402" in msg:
                # 整家帳號級別額度／權限錯誤，才冷卻此供應商所有模型
                _PROVIDER_LAST_ERROR[status_name] = "帳號今日免費額度已用完（等每日重置）" if "429" in msg else msg[:60]
                for m in raw_candidates:
                    _mark_model_cooldown(f"{prefix}{m}", DAILY_QUOTA_COOLDOWN_SECONDS)
            elif "模型單日額度" in msg:
                # 單一模型 RPD 用滿（如 Groq 單模型 100 RPD），僅冷卻該模型並立刻換同家下一顆！
                _PROVIDER_LAST_ERROR[status_name] = f"{cur_model} 今日額度已滿"
                _mark_model_cooldown(cooldown_key, DAILY_QUOTA_COOLDOWN_SECONDS)
            elif "429" in msg or "速率限制" in msg:
                _PROVIDER_LAST_ERROR[status_name] = "暫時觸發速率限制 (429)"
                _mark_model_cooldown(cooldown_key, 90.0)
            elif "逾時" in msg:
                _PROVIDER_LAST_ERROR[status_name] = "暫時回應逾時"
                _mark_model_cooldown(cooldown_key, TIMEOUT_COOLDOWN_SECONDS)
            else:
                _PROVIDER_LAST_ERROR[status_name] = msg[:60]
                _mark_model_cooldown(cooldown_key, MODEL_COOLDOWN_SECONDS)
            raise

    # 單發依序接力（不並發雙發浪費額度），遇到單顆 429/5xx 立即換同家下一顆，全數不可用再交棒給下一家供應商
    last_error = f"{provider_tag} 服務暫時忙碌，請稍後再試。"
    for idx, cur_model in enumerate(candidates):
        if not _has_any_healthy_model([f"{prefix}{cur_model}"]) and idx > 0:
            continue
        has_next = idx + 1 < len(candidates)
        per_model_timeout = min(timeout, 18.0 if max_tokens > 600 else 10.0)
        try:
            return await _invoke_one(cur_model, per_model_timeout)
        except LLMError as exc:
            last_error = str(exc)
            if "帳號單日免費額度" in last_error or "401" in last_error or "403" in last_error:
                raise LLMError(last_error) from exc
            if has_next:
                continue
            raise LLMError(last_error) from exc

    raise LLMError(last_error)


async def _call_nvidia_nim(
    messages: List[Dict[str, str]],
    *,
    system_prompt: str,
    models: List[str],
    api_key: str,
    base_url: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    timeout: float,
) -> str:
    return await _call_openai_pool(
        messages,
        provider_tag="nim",
        system_prompt=system_prompt,
        models=models,
        api_key=api_key,
        base_url=base_url,
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=json_mode,
        timeout=timeout,
        disable_thinking_kwargs=True,
    )


async def chat_completion(
    messages: List[Dict[str, str]],
    *,
    system_prompt: str = "",
    temperature: float = 0.6,
    max_tokens: int = 600,
    json_mode: bool = False,
    thinking_level: Optional[str] = "MINIMAL",
    timeout: float = 40.0,
) -> str:
    """呼叫設定好的 AI 模型並回傳文字結果。
    五雲端高速競速與自動備援：
      1. 依啟用狀態（/ai_provider）與即時速度（EWMA），在 Groq / NVIDIA NIM / Gemini Fast / Cloudflare Workers AI / OpenRouter 之間自動競速（1.5s 階梯補位）與故障轉移。
      2. 次要雲端池（Google Gemma 4，僅於高速池全掛時啟用，避免 503 空等）。
      3. 可選自訂 OpenAI 相容端點（OPENAI_API_KEY）。
    """
    cfg = get_llm_config()
    provider = cfg["provider"]
    model = cfg["model"]
    disabled = _db.get_disabled_providers()
    backup_model = os.environ.get("OPENAI_FALLBACK_MODEL", "").strip() or DEFAULT_OPENAI_MODEL
    backup_timeout = max(timeout, 90.0 + max_tokens * 0.25)

    async def _try_custom_openai() -> Optional[str]:
        if not cfg["openai_key"]:
            return None
        return await _call_openai_compat(
            messages,
            system_prompt=system_prompt,
            model=backup_model if provider != "openai" else model,
            api_key=cfg["openai_key"],
            base_url=cfg["openai_base"],
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            timeout=backup_timeout,
            emit_progress=True,
            disable_thinking_kwargs=True,
        )

    if provider == "openai":
        if not cfg["openai_key"]:
            raise LLMError(
                "尚未設定 `OPENAI_API_KEY`！請在 `.env` 設定金鑰（或設定 `GEMINI_API_KEY` / `GROQ_API_KEY` / `NVIDIA_API_KEY`）。"
            )
        res = await _try_custom_openai()
        assert res is not None
        return res

    all_gemini = [model] + [m for m in cfg["fallbacks"] if m and m != model]
    fast_gemini = [m for m in all_gemini if not _is_slow_gemma_model(m)]
    slow_gemma = [m for m in all_gemini if _is_slow_gemma_model(m)]

    # 建構所有「已設金鑰 + 未被停用 + 至少一顆模型健康」的高速雲端通道
    # 每項為 (route_name, latency_score, factory)
    active_pools: List[tuple[str, float, Callable[[], Awaitable[str]]]] = []
    cooling_pools: List[tuple[str, float, Callable[[], Awaitable[str]]]] = []

    def _register_pool(
        name: str,
        healthy: bool,
        factory: Callable[[], Awaitable[str]],
    ) -> None:
        lat = _get_route_latency(f"pool:{name}", _DEFAULT_POOL_LATENCY.get(f"pool:{name}", 2.0))
        entry = (name, lat, factory)
        if healthy:
            active_pools.append(entry)
        else:
            cooling_pools.append(entry)

    if cfg["groq_key"] and "groq" not in disabled:
        def _groq_extra_body(cur_model: str) -> Dict[str, Any]:
            ml = cur_model.lower()
            if "qwen" in ml:
                return {"reasoning_effort": "none"}
            if "gpt-oss" in ml:
                return {"reasoning_effort": "low"}
            return {}

        async def _try_groq() -> str:
            t0 = time.monotonic()
            res = await _call_openai_pool(
                messages,
                provider_tag="groq",
                system_prompt=system_prompt,
                models=cfg["groq_models"],
                api_key=cfg["groq_key"],
                base_url=cfg["groq_base"],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=min(timeout, 16.0 if max_tokens > 600 else 8.0),
                disable_thinking_kwargs=False,
                extra_body_fn=_groq_extra_body,
            )
            _record_route_latency("pool:groq", time.monotonic() - t0)
            return res

        _register_pool(
            "groq",
            _has_any_healthy_model([f"groq:{m}" for m in cfg["groq_models"]]),
            _try_groq,
        )

    if cfg["nvidia_key"] and "nvidia" not in disabled:
        async def _try_nvidia() -> str:
            t0 = time.monotonic()
            res = await _call_nvidia_nim(
                messages,
                system_prompt=system_prompt,
                models=cfg["nvidia_models"],
                api_key=cfg["nvidia_key"],
                base_url=cfg["nvidia_base"],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=timeout,
            )
            _record_route_latency("pool:nvidia", time.monotonic() - t0)
            return res

        _register_pool(
            "nvidia",
            _has_any_healthy_model([f"nim:{m}" for m in cfg["nvidia_models"]]),
            _try_nvidia,
        )

    if cfg["gemini_key"] and fast_gemini and "gemini" not in disabled:
        async def _try_fast_gemini() -> str:
            t0 = time.monotonic()
            res = await _call_gemini(
                messages,
                system_prompt=system_prompt,
                model=fast_gemini[0],
                fallbacks=fast_gemini[1:],
                api_key=cfg["gemini_key"],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                thinking_level=thinking_level,
                timeout=min(timeout, 16.0 if max_tokens > 600 else 8.0),
            )
            _record_route_latency("pool:gemini", time.monotonic() - t0)
            return res

        _register_pool(
            "gemini",
            _has_any_healthy_model(fast_gemini),
            _try_fast_gemini,
        )

    if cfg["cloudflare_key"] and cfg["cloudflare_account"] and "cloudflare" not in disabled:
        async def _try_cloudflare() -> str:
            t0 = time.monotonic()
            res = await _call_openai_pool(
                messages,
                provider_tag="cloudflare",
                system_prompt=system_prompt,
                models=cfg["cloudflare_models"],
                api_key=cfg["cloudflare_key"],
                base_url=cfg["cloudflare_base"],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=min(timeout, 18.0 if max_tokens > 600 else 10.0),
                disable_thinking_kwargs=False,
            )
            _record_route_latency("pool:cloudflare", time.monotonic() - t0)
            return res

        _register_pool(
            "cloudflare",
            _has_any_healthy_model([f"cloudflare:{m}" for m in cfg["cloudflare_models"]]),
            _try_cloudflare,
        )

    if cfg["openrouter_key"] and "openrouter" not in disabled:
        async def _try_openrouter() -> str:
            t0 = time.monotonic()
            res = await _call_openai_pool(
                messages,
                provider_tag="openrouter",
                system_prompt=system_prompt,
                models=cfg["openrouter_models"],
                api_key=cfg["openrouter_key"],
                base_url=cfg["openrouter_base"],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=min(timeout, 18.0 if max_tokens > 600 else 10.0),
                disable_thinking_kwargs=False,
                extra_headers={
                    "HTTP-Referer": "https://github.com/fiseleo/AdminBot",
                    "X-Title": "AdminBot",
                },
                extra_body_fn=lambda _m: {"reasoning": {"enabled": False}},
            )
            _record_route_latency("pool:openrouter", time.monotonic() - t0)
            return res

        _register_pool(
            "openrouter",
            _has_any_healthy_model([f"openrouter:{m}" for m in cfg["openrouter_models"]]),
            _try_openrouter,
        )

    if cfg["cerebras_key"] and "cerebras" not in disabled:
        def _cerebras_extra_body(cur_model: str) -> Dict[str, Any]:
            ml = cur_model.lower()
            if "qwen" in ml:
                return {"disable_reasoning": True}
            if "gpt-oss" in ml:
                return {"reasoning_effort": "low"}
            return {}

        async def _try_cerebras() -> str:
            t0 = time.monotonic()
            res = await _call_openai_pool(
                messages,
                provider_tag="cerebras",
                system_prompt=system_prompt,
                models=cfg["cerebras_models"],
                api_key=cfg["cerebras_key"],
                base_url=cfg["cerebras_base"],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=min(timeout, 16.0 if max_tokens > 600 else 8.0),
                disable_thinking_kwargs=False,
                extra_body_fn=_cerebras_extra_body,
            )
            _record_route_latency("pool:cerebras", time.monotonic() - t0)
            return res

        _register_pool(
            "cerebras",
            _has_any_healthy_model([f"cerebras:{m}" for m in cfg["cerebras_models"]]),
            _try_cerebras,
        )

    if not active_pools and not cooling_pools and not (cfg["gemini_key"] and slow_gemma and "gemini" not in disabled) and not cfg["openai_key"]:
        raise LLMError(
            "目前沒有任何已啟用且設定金鑰的 AI 供應商！請檢查 `.env` 或使用 `/ai_status` 與 `/ai_provider`。"
        )

    # 輪流接力（Round-Robin）：依棒次順序（預設 Groq → NVIDIA NIM → OpenRouter → Gemini → Cloudflare → OpenCode）
    # 從目前游標 _RELAY_CURSOR 開始輪流發送（純單發不浪費額度），本棒成功即交棒給下一家，失敗則立刻換下一棒接手！
    global _RELAY_CURSOR, _LAST_PROVIDER_USED
    relay_order = get_relay_order()
    start_idx = _RELAY_CURSOR % len(relay_order)
    rotated_names = relay_order[start_idx:] + relay_order[:start_idx]

    active_map = {name: fn for name, _, fn in active_pools}
    cooling_map = {name: fn for name, _, fn in cooling_pools}

    relay_active = [(name, active_map[name]) for name in rotated_names if name in active_map]
    relay_cooling = [(name, cooling_map[name]) for name in rotated_names if name in cooling_map]

    last_err: Optional[LLMError] = None

    # 第 1 層：健康雲端輪流接力（單發不雙燒額度）
    for name, fn in relay_active:
        try:
            res = await fn()
            _PROVIDER_CALL_COUNTS[name] = _PROVIDER_CALL_COUNTS.get(name, 0) + 1
            _LAST_PROVIDER_USED = name
            _RELAY_CURSOR = (relay_order.index(name) + 1) % len(relay_order)
            return res
        except LLMError as exc:
            last_err = exc

    # 第 2 層：次要雲端池（Google Gemma 4，僅在主接力棒全數失敗或冷卻時啟用）
    if cfg["gemini_key"] and slow_gemma and "gemini" not in disabled and (
        _has_any_healthy_model(slow_gemma) or (not relay_cooling and not cfg["openai_key"])
    ):
        try:
            res = await _call_gemini(
                messages,
                system_prompt=system_prompt,
                model=slow_gemma[0],
                fallbacks=slow_gemma[1:],
                api_key=cfg["gemini_key"],
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                thinking_level=thinking_level,
                timeout=min(timeout, 14.0 if max_tokens > 600 else 6.5),
            )
            _PROVIDER_CALL_COUNTS["gemini"] = _PROVIDER_CALL_COUNTS.get("gemini", 0) + 1
            _LAST_PROVIDER_USED = "gemini"
            return res
        except LLMError as exc:
            last_err = exc

    # 第 3 層：可選自訂 OpenAI 相容端點
    if cfg["openai_key"]:
        res = await _try_custom_openai()
        if res is not None:
            return res

    # 最後兜底：若所有雲端都曾進入冷卻，仍依接力順序試一次
    for name, fn in relay_cooling:
        try:
            res = await fn()
            _PROVIDER_CALL_COUNTS[name] = _PROVIDER_CALL_COUNTS.get(name, 0) + 1
            _LAST_PROVIDER_USED = name
            _RELAY_CURSOR = (relay_order.index(name) + 1) % len(relay_order)
            return res
        except LLMError as exc:
            last_err = exc

    raise last_err or LLMError("所有已啟用的 AI 服務目前皆忙碌或達上限，請稍後再試。")


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    """容錯解析 AI 回傳的 JSON（支援 ```json ... ``` 或夾雜前後文）。"""
    text = strip_thoughts(raw_text)
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)

    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    raise LLMError("AI 回傳的格式無法解析，請再試一次。")
