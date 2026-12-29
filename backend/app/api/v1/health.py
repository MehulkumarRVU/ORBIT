from __future__ import annotations

import platform
import shutil
import time
from pathlib import Path

import psutil
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.intelligence.router import get_router
from app.modules.video_service import ffmpeg_available
from app.schemas.schemas import HealthResponse, SystemStatsResponse

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health(db: Session = Depends(get_db)) -> HealthResponse:
    settings = get_settings()
    try:
        db.execute(text("SELECT 1"))
        db_status = "healthy"
    except Exception:
        db_status = "error"

    ai_router = get_router()
    ollama_ok, ollama_models = await ai_router.local.health_check()

    return HealthResponse(
        status="healthy" if db_status == "healthy" else "degraded",
        service="orbit-api",
        version=settings.app_version,
        database=db_status,
        ollama_available=ollama_ok,
        ollama_models=ollama_models,
        cloud_configured=ai_router.cloud.is_configured,
        ffmpeg_available=ffmpeg_available(),
    )


@router.get("/system/stats", response_model=SystemStatsResponse)
async def system_stats() -> SystemStatsResponse:
    vm = psutil.virtual_memory()
    disk = shutil.disk_usage(Path.home().anchor or ".")
    boot = psutil.boot_time()
    return SystemStatsResponse(
        os=f"{platform.system()} {platform.release()}",
        cpu_percent=psutil.cpu_percent(interval=0.1),
        cpu_cores=psutil.cpu_count(logical=True) or 1,
        ram_total_gb=round(vm.total / (1024**3), 2),
        ram_used_gb=round(vm.used / (1024**3), 2),
        ram_percent=vm.percent,
        disk_total_gb=round(disk.total / (1024**3), 2),
        disk_free_gb=round(disk.free / (1024**3), 2),
        disk_percent=round((disk.used / disk.total) * 100, 1) if disk.total else 0.0,
        uptime_seconds=max(0, int(time.time() - boot)),
    )
