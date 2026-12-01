"""Bound and verify multipart image uploads before decoding them."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import BinaryIO

from PIL import Image
from fastapi import HTTPException, Request
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

_CHUNK_BYTES = 64 * 1024
_MULTIPART_OVERHEAD_BYTES = 64 * 1024
_MAX_IMAGE_PIXELS = 16_000_000

IMAGE_UPLOAD_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                },
            },
        },
    },
}


class _UploadTooLarge(MultiPartException):
    pass


class _ImageMultipartParser(MultiPartParser):
    def __init__(self, request: Request, max_bytes: int):
        super().__init__(request.headers, _multipart_chunks(request, max_bytes), max_files=1, max_fields=0)
        self._max_bytes = max_bytes
        self._file_bytes = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        self._file_bytes += end - start
        if self._file_bytes > self._max_bytes:
            raise _UploadTooLarge("Image file is too large")
        super().on_part_data(data, start, end)

    async def parse(self) -> FormData:
        try:
            return await super().parse()
        except BaseException:
            for file in self._files_to_close_on_error:
                file.close()
            raise


async def _multipart_chunks(request: Request, max_bytes: int) -> AsyncIterator[bytes]:
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > max_bytes + _MULTIPART_OVERHEAD_BYTES:
            raise _UploadTooLarge("Multipart body is too large")
        for start in range(0, len(chunk), _CHUNK_BYTES):
            yield chunk[start:start + _CHUNK_BYTES]


@asynccontextmanager
async def image_upload(request: Request, max_bytes: int) -> AsyncIterator[BinaryIO]:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(status_code=400, detail="A multipart image is required")

    try:
        form = await _ImageMultipartParser(request, max_bytes).parse()
    except _UploadTooLarge as exc:
        raise HTTPException(status_code=413, detail=exc.message) from None
    except (MultiPartException, ValueError, ClientDisconnect):
        raise HTTPException(status_code=400, detail="Invalid multipart image upload") from None

    try:
        file = form.get("file")
        if not isinstance(file, UploadFile) or not file.size:
            raise HTTPException(status_code=400, detail="An image file is required")
        yield file.file
    finally:
        await form.close()


@contextmanager
def verified_image(file: BinaryIO) -> Iterator[Image.Image]:
    try:
        with Image.open(file) as source:
            if source.width * source.height > _MAX_IMAGE_PIXELS:
                raise HTTPException(status_code=413, detail="Image dimensions are too large")
            source.verify()
        file.seek(0)
        with Image.open(file) as source:
            yield source
    except Image.DecompressionBombError:
        raise HTTPException(status_code=413, detail="Image dimensions are too large") from None
    except (OSError, SyntaxError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid image file") from None
