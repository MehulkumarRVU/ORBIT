from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.security.authority import SecurityAuthority

router = APIRouter()
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_WIDTH = 1920
MAX_IMAGE_HEIGHT = 1080


def jpeg_dimensions(payload: bytes | bytearray) -> tuple[int, int]:
    """Validate bounded baseline JPEG framing and return its encoded dimensions."""
    if len(payload) < 16 or payload[0:2] != b"\xff\xd8":
        raise ValueError("Image is not a JPEG stream.")

    offset = 2
    dimensions: tuple[int, int] | None = None
    scan_started = False
    scan_has_data = False
    while offset < len(payload):
        if not scan_started:
            if payload[offset] != 0xFF:
                raise ValueError("Malformed JPEG marker sequence.")
            while offset < len(payload) and payload[offset] == 0xFF:
                offset += 1
            if offset >= len(payload):
                raise ValueError("JPEG marker is incomplete.")
            marker = payload[offset]
            offset += 1
            if marker == 0xD9:
                raise ValueError("JPEG ended before image data.")
            if marker in {0xD8, 0x01, *range(0xD0, 0xD8)}:
                continue
            if offset + 2 > len(payload):
                raise ValueError("JPEG segment length is incomplete.")
            segment_length = int.from_bytes(payload[offset : offset + 2], "big")
            if segment_length < 2 or offset + segment_length > len(payload):
                raise ValueError("JPEG segment length is invalid.")
            if marker == 0xC0:
                if dimensions is not None or segment_length < 8:
                    raise ValueError("JPEG frame header is invalid.")
                height = int.from_bytes(payload[offset + 3 : offset + 5], "big")
                width = int.from_bytes(payload[offset + 5 : offset + 7], "big")
                component_count = payload[offset + 7]
                if segment_length != 8 + 3 * component_count or component_count < 1:
                    raise ValueError("JPEG frame component data is invalid.")
                dimensions = (width, height)
            elif marker in {0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                raise ValueError("Only baseline JPEG captures are accepted.")
            elif marker == 0xDA:
                if dimensions is None or segment_length < 6:
                    raise ValueError("JPEG scan header is invalid.")
                scan_components = payload[offset + 2]
                if segment_length != 6 + 2 * scan_components or scan_components < 1:
                    raise ValueError("JPEG scan component data is invalid.")
                offset += segment_length
                scan_started = True
                continue
            offset += segment_length
            continue

        # Canvas JPEGs use one baseline scan. Accept stuffed bytes and restart
        # markers inside it, and require a final EOI marker with no trailing data.
        if payload[offset] == 0xFF:
            offset += 1
            while offset < len(payload) and payload[offset] == 0xFF:
                offset += 1
            if offset >= len(payload):
                raise ValueError("JPEG scan is truncated.")
            marker = payload[offset]
            offset += 1
            if marker == 0x00:
                scan_has_data = True
                continue
            if marker in range(0xD0, 0xD8):
                continue
            if marker == 0xD9:
                if offset != len(payload):
                    raise ValueError("JPEG has trailing data.")
                if not scan_has_data:
                    raise ValueError("JPEG scan is empty.")
                assert dimensions is not None
                return dimensions
            raise ValueError("Unsupported or malformed JPEG scan.")
        scan_has_data = True
        offset += 1

    raise ValueError("JPEG is missing its end marker.")


async def _read_bounded_body(request: Request) -> bytearray:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length.") from exc
        if declared_length < 0:
            raise HTTPException(status_code=400, detail="Invalid Content-Length.")
        if declared_length > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Screen image exceeds the 2 MiB limit.")

    buffer = bytearray()
    try:
        async for chunk in request.stream():
            if len(buffer) + len(chunk) > MAX_IMAGE_BYTES:
                buffer.clear()
                raise HTTPException(status_code=413, detail="Screen image exceeds the 2 MiB limit.")
            buffer.extend(chunk)
    except BaseException:
        buffer.clear()
        raise
    return buffer


@router.post("/screen/capture")
async def receive_one_shot_capture(
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, int | bool | str]:
    """Authorize, validate, then discard one bounded in-memory JPEG capture."""
    authority = SecurityAuthority(db)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "image/jpeg":
        raise HTTPException(status_code=415, detail="Only image/jpeg captures are accepted.")
    preflight = authority.authorize(
        "screen_capture",
        resource_summary="screen:one-shot-jpeg",
        payload={"content_type": "image/jpeg"},
        allow_daily_policy=False,
    )
    if not preflight.allowed:
        status = 409 if preflight.approval_status == "stopped" else 403
        raise HTTPException(status_code=status, detail=preflight.reason)

    payload = await _read_bounded_body(request)
    try:
        try:
            width, height = jpeg_dimensions(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not (1 <= width <= MAX_IMAGE_WIDTH and 1 <= height <= MAX_IMAGE_HEIGHT):
            raise HTTPException(status_code=413, detail="Screen image dimensions exceed 1920×1080.")

        decision = authority.authorize(
            "screen_capture",
            resource_summary="screen:one-shot-jpeg",
            payload={"content_type": "image/jpeg", "byte_count": len(payload), "width": width, "height": height},
            allow_daily_policy=False,
        )
        if not decision.allowed:
            status = 409 if decision.approval_status == "stopped" else 403
            raise HTTPException(status_code=status, detail=decision.reason)

        # Recheck after validation/authorization so a concurrent Stop prevents a
        # successful receipt. No image bytes or content are passed to the audit.
        final_gate = authority.authorize(
            "screen_capture",
            resource_summary="screen:one-shot-jpeg",
            payload={"byte_count": len(payload), "width": width, "height": height},
            allow_daily_policy=False,
            audit_on_allow=True,
        )
        if not final_gate.allowed:
            status = 409 if final_gate.approval_status == "stopped" else 403
            raise HTTPException(status_code=status, detail=final_gate.reason)
        return {
            "accepted": True,
            "stored": False,
            "width": width,
            "height": height,
            "bytes_received": len(payload),
            "note": "Capture validated and discarded; no image analysis was performed.",
        }
    finally:
        payload.clear()
