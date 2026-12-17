"""Optional private Teochew TTS. Only text and register cross the Unix socket."""
from __future__ import annotations

import asyncio
from typing import Literal

import aiohttp
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from chatvoice.speech_service import MAX_AUDIO_BYTES, SpeechAudio, _wav_info

MAX_CHARS = 100


class TeoReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=MAX_CHARS, pattern=r"\S")
    mode: Literal["literary", "colloquial"]
    save: bool = Field(False, strict=True)


async def synthesize(socket_path: str, req: TeoReadRequest) -> SpeechAudio:
    connector = aiohttp.UnixConnector(path=socket_path)
    timeout = aiohttp.ClientTimeout(total=130, connect=5)
    try:
        async with aiohttp.ClientSession(connector=connector, timeout=timeout, auto_decompress=False) as client:
            async with client.post(
                "http://localhost/synthesize", allow_redirects=False,
                json={"text": " ".join(req.text.split()), "mode": req.mode},
            ) as response:
                if response.status == 429:
                    raise HTTPException(429, "潮读正在合成，请稍后重试")
                if response.status == 400:
                    raise HTTPException(400, "请使用含汉字的短句，避免特殊标记。")
                if response.status != 200:
                    raise HTTPException(503, "潮读暂时不可用，请稍后重试")
                size = response.content_length
                if response.content_type != "audio/wav" or not size or size > MAX_AUDIO_BYTES:
                    raise HTTPException(502, "潮读未返回有效音频")
                data = await response.content.readexactly(size)
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        raise HTTPException(503, "潮读服务未响应，请稍后重试") from None
    await asyncio.to_thread(_wav_info, data)
    label = "潮汕话 · 文读" if req.mode == "literary" else "潮汕话 · 口语"
    return SpeechAudio(data, "audio/wav", "TeoRead TTS", label, "TeoRead")
