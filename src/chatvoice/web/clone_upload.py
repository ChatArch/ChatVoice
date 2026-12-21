"""Bound authenticated one-shot voice uploads before decoding multipart data."""
from __future__ import annotations

from fastapi import HTTPException, Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from chatvoice.speech_service import MAX_REFERENCE_BYTES

_BODY_LIMIT = MAX_REFERENCE_BYTES + 64 * 1024  # form headers, target text and reference transcript


class _TooLarge(MultiPartException):
    pass


class _ReferenceForm(MultiPartParser):
    # Keep the reference in memory even on Starlette versions using the old
    # spool threshold name. The complete request is bounded before parsing.
    spool_max_size = max_file_size = _BODY_LIMIT
    complete = False

    def on_end(self) -> None:
        self.complete = True
        super().on_end()


async def read_reference_form(request: Request) -> tuple[str, bytes, str, bool, str | None]:
    length = request.headers.get("content-length")
    if length is not None:
        if len(length) > 20 or not length.isascii() or not length.isdigit():
            raise HTTPException(400, "无效的上传长度。")
        if int(length) > _BODY_LIMIT:
            raise HTTPException(413, "参考音上传超过大小限制。")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "请使用 multipart/form-data 上传参考音。")

    async def bounded_stream():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > _BODY_LIMIT:
                raise _TooLarge("参考音上传超过大小限制。")
            yield chunk

    try:
        parser = _ReferenceForm(request.headers, bounded_stream(), max_files=1, max_fields=5)
        form = await parser.parse()
    except _TooLarge as exc:
        raise HTTPException(413, exc.message) from None
    except (MultiPartException, ValueError, LookupError):
        raise HTTPException(400, "无法解析参考音表单。") from None
    try:
        required = {"reference_audio", "text", "prompt_text", "consent"}
        if (not parser.complete or len(form.multi_items()) != len(form) or not required.issubset(form)
                or set(form) - required - {"save", "language"}):
            raise HTTPException(400, "请提供参考音、逐字稿、合成文本和明确授权，不要重复或添加其他字段。")
        if form["consent"] != "true":
            raise HTTPException(400, "请先确认已获得声音本人授权。")
        if form.get("save", "false") not in ("true", "false"):
            raise HTTPException(400, "保存选项必须为 true 或 false。")
        file = form["reference_audio"]
        if not isinstance(file, UploadFile):
            raise HTTPException(400, "请上传参考音文件。")
        audio = await file.read(MAX_REFERENCE_BYTES + 1)
        if len(audio) > MAX_REFERENCE_BYTES:
            raise HTTPException(413, "参考音不能超过 4 MiB。")
        return form["text"], audio, form["prompt_text"], form.get("save") == "true", form.get("language")
    finally:
        await form.close()
