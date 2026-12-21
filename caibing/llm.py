"""非同步 LLM 客戶端：預設使用 Google AI Studio 免費 Gemma 4 模型，
亦支援切換任何 OpenAI 相容端點（例如 OpenRouter、Ollama、Groq 等）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

import httpx

DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"
DEFAULT_GEMINI_FALLBACKS = ("gemini-3-flash-preview", "gemma-4-26b-a4b-it")
DEFAULT_OPENAI_MODEL = "google/gemma-4-26b-a4b-it:free"
DEFAULT_OPENAI_BASE_URL = "https://openrouter.ai/api/v1"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

# 模型異常（503 / 429 / 逾時）冷卻時間（秒），避免每句都重複打到塞車模型浪費時間與額度
MODEL_COOLDOWN_SECONDS = 300.0
_MODEL_COOLDOWN_UNTIL: Dict[str, float] = {}

# 共用 Keep-Alive HTTP Client（依 event loop 分離，省去每次重新 TCP/TLS 握手）
_CLIENT_CACHE: Dict[int, httpx.AsyncClient] = {}


def _get_http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    key = id(loop)
    client = _CLIENT_CACHE.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=60.0),
        )
        _CLIENT_CACHE[key] = client
    return client


def _order_candidate_models(models: List[str]) -> List[str]:
    """將未在冷卻中的健康模型排前面，冷卻中的模型墊後（若全數冷卻則依冷卻結束順序嘗試）。"""
    now = time.monotonic()
    healthy = [m for m in models if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) <= now]
    cooling = sorted(
        [m for m in models if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) > now],
        key=lambda m: _MODEL_COOLDOWN_UNTIL.get(m, 0.0),
    )
    return healthy + cooling


def _mark_model_cooldown(model: str, seconds: float = MODEL_COOLDOWN_SECONDS) -> None:
    _MODEL_COOLDOWN_UNTIL[model] = time.monotonic() + seconds

# 避免意外洩漏思考標籤（如 OpenRouter 或其他相容端點回傳 <thought>...</thought>）
_THOUGHT_TAG_RE = re.compile(
    r"<(?:thought|think)>.*?</(?:thought|think)>",
    re.DOTALL | re.IGNORECASE,
)


class LLMError(RuntimeError):
    """LLM 呼叫失敗時拋出的人類可讀錯誤。"""


def get_llm_config() -> Dict[str, Any]:
    """讀取目前環境變數設定的 AI 供應商、金鑰與模型。"""
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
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
        elif openai_key:
            provider = "openai"
        else:
            provider = "gemini"

    if not model:
        model = DEFAULT_GEMINI_MODEL if provider == "gemini" else DEFAULT_OPENAI_MODEL

    raw_fallbacks = os.environ.get("CAIBING_AI_FALLBACK_MODELS", "").strip()
    if raw_fallbacks:
        fallbacks = [m.strip() for m in raw_fallbacks.split(",") if m.strip()]
    elif provider == "gemini":
        fallbacks = list(DEFAULT_GEMINI_FALLBACKS)
    else:
        fallbacks = []

    return {
        "provider": provider,
        "model": model,
        "fallbacks": fallbacks,
        "gemini_key": gemini_key,
        "openai_key": openai_key,
        "openai_base": openai_base,
    }


def is_configured() -> bool:
    cfg = get_llm_config()
    if cfg["provider"] == "gemini":
        return bool(cfg["gemini_key"])
    return bool(cfg["openai_key"])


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
        req_timeout = min(timeout, 12.0) if has_next else timeout
        for attempt in range(2):
            try:
                resp = await client.post(url, headers=headers, json=body, timeout=req_timeout)
            except httpx.TimeoutException as exc:
                last_error = "AI 回應逾時，請稍後再試一次。"
                _mark_model_cooldown(cur_model, 120.0)
                if has_next:
                    break
                if attempt == 0:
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
                last_error = "目前免費 AI 額度忙碌中（速率限制），請稍候幾秒再試。"
                _mark_model_cooldown(cur_model, 120.0)
                if has_next:
                    break
                if attempt == 0:
                    await asyncio.sleep(1.5)
                    continue
                raise LLMError(last_error)

            if resp.status_code >= 500 or resp.status_code == 404:
                last_error = f"AI 服務暫時忙碌（HTTP {resp.status_code}），請稍後再試。"
                _mark_model_cooldown(cur_model, MODEL_COOLDOWN_SECONDS)
                if has_next:
                    break
                if attempt == 0:
                    await asyncio.sleep(1.0)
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
) -> str:
    url = f"{base_url}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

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
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    client = _get_http_client()
    for attempt in range(2):
        try:
            resp = await client.post(url, headers=headers, json=body, timeout=timeout)
        except httpx.TimeoutException as exc:
            if attempt == 0:
                await asyncio.sleep(0.5)
                continue
            raise LLMError("AI 回應逾時，請稍後再試一次。") from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"無法連線到 AI 服務：{exc}") from exc

        if resp.status_code == 400 and "response_format" in body:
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
    """呼叫設定好的 AI 模型並回傳文字結果。"""
    cfg = get_llm_config()
    provider = cfg["provider"]
    model = cfg["model"]

    if provider == "gemini":
        if not cfg["gemini_key"]:
            raise LLMError(
                "尚未設定 `GEMINI_API_KEY`！請到 Google AI Studio 免費申請金鑰並填入 `.env`（預設使用免費 `gemma-4-26b-a4b-it`）。"
            )
        return await _call_gemini(
            messages,
            system_prompt=system_prompt,
            model=model,
            fallbacks=cfg["fallbacks"],
            api_key=cfg["gemini_key"],
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            thinking_level=thinking_level,
            timeout=timeout,
        )

    if not cfg["openai_key"]:
        raise LLMError(
            "尚未設定 `OPENAI_API_KEY`！請在 `.env` 設定金鑰（或改用 `GEMINI_API_KEY` 免費使用 Gemma 4）。"
        )
    return await _call_openai_compat(
        messages,
        system_prompt=system_prompt,
        model=model,
        api_key=cfg["openai_key"],
        base_url=cfg["openai_base"],
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=json_mode,
        timeout=timeout,
    )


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
