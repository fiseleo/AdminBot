"""Discord 即時進度條輔助工具：當請求切換至本機 AI（llama.cpp）時自動顯示即時生成進度。

- 走雲端快速 API（Gemini / Gemma 4）時完全不發送進度條，避免洗版。
- 僅在本機 LLM 啟動時即時建立暫時進度訊息，每 ~1.5 秒更新進度條、已生成字數、速度（tok/s）與耗時。
- 完成後自動刪除暫時進度訊息，讓正式結果乾淨呈現。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Optional

import discord

from . import llm


def _render_bar(pct: int, width: int = 16) -> str:
    pct = max(0, min(100, pct))
    filled = round(pct / 100 * width)
    return "█" * filled + "░" * (width - filled)


def _render_spinner_bar(step: int, width: int = 16) -> str:
    pos = step % (width - 2)
    return "░" * pos + "███" + "░" * (width - 3 - pos)


class LocalLLMProgress:
    """非同步 context manager：僅在本機 LLM 觸發時於 Discord 顯示即時進度條。"""

    def __init__(
        self,
        *,
        channel: Optional[discord.abc.Messageable] = None,
        reply_to: Optional[discord.Message] = None,
        label: str = "AI 回應生成中",
        update_interval: float = 1.4,
    ) -> None:
        self.channel = channel or (reply_to.channel if reply_to is not None else None)
        self.reply_to = reply_to
        self.label = label
        self.update_interval = max(1.0, update_interval)

        self._token = None
        self._status_msg: Optional[discord.Message] = None
        self._ticker_task: Optional[asyncio.Task] = None
        self._state: Dict[str, Any] = {}
        self._started_at: float = 0.0
        self._active: bool = False
        self._closed: bool = False
        self._step: int = 0
        self._last_text: str = ""

    def _format_text(self) -> str:
        stage = self._state.get("stage", "prompt")
        elapsed = max(0.0, time.monotonic() - self._started_at) if self._started_at else 0.0
        tokens = int(self._state.get("tokens", 0))
        chars = int(self._state.get("chars", 0))
        max_tokens = max(1, int(self._state.get("max_tokens", 300)))
        tps = float(self._state.get("tps", 0.0))

        header = f"🖥️ **本機 AI｜{self.label}**（無思考加速模式）"
        if stage == "prompt" or tokens == 0:
            bar = _render_spinner_bar(self._step)
            return f"{header}\n`{bar}` 讀取上下文中…｜已耗時 `{elapsed:.1f}s`"

        if stage == "done":
            bar = _render_bar(100)
            tps_str = f" · `{tps:.1f}` tok/s" if tps > 0 else ""
            return f"{header}\n`{bar}` **100%**｜共 `{chars}` 字{tps_str}｜耗時 `{elapsed:.1f}s`"

        # 依任務上限估算實際輸出進度（實際通常在上限的 45%~65% 結束，最高顯示至 95%）
        est_target = max(60, min(max_tokens, int(max_tokens * 0.55)))
        pct = min(95, max(8, int(tokens / est_target * 100)))
        bar = _render_bar(pct)
        tps_str = f" · `{tps:.1f}` tok/s" if tps > 0 else ""
        return f"{header}\n`{bar}` **{pct}%**｜已生成 `{chars}` 字{tps_str}｜已耗時 `{elapsed:.1f}s`"

    async def _push_update(self) -> None:
        if self._closed or not self._active:
            return
        text = self._format_text()
        if text == self._last_text:
            return
        self._last_text = text
        try:
            if self._status_msg is None:
                if self.reply_to is not None:
                    self._status_msg = await self.reply_to.reply(text, mention_author=False)
                elif self.channel is not None:
                    self._status_msg = await self.channel.send(text)
            else:
                await self._status_msg.edit(content=text)
        except discord.HTTPException:
            pass

    async def _ticker_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(self.update_interval)
                self._step += 1
                await self._push_update()
        except asyncio.CancelledError:
            return

    async def _on_event(self, event: Dict[str, Any]) -> None:
        if self._closed:
            return
        self._state = dict(event)
        if not self._active:
            self._active = True
            self._started_at = time.monotonic()
            await self._push_update()
            if self._ticker_task is None:
                self._ticker_task = asyncio.create_task(self._ticker_loop())
        elif event.get("stage") == "done":
            # 結束前交給 __aexit__ 清理
            return

    async def __aenter__(self) -> "LocalLLMProgress":
        self._token = llm.set_progress_callback(self._on_event)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self._closed = True
        if self._token is not None:
            llm.reset_progress_callback(self._token)
            self._token = None
        if self._ticker_task is not None:
            self._ticker_task.cancel()
            try:
                await self._ticker_task
            except asyncio.CancelledError:
                pass
            self._ticker_task = None
        if self._status_msg is not None:
            try:
                await self._status_msg.delete()
            except discord.HTTPException:
                pass
            self._status_msg = None
