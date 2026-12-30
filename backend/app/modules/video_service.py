from __future__ import annotations

import json
import os
import shutil
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.intelligence.router import IntelligenceRouter
from app.models.entities import VideoProject
from app.schemas.schemas import VideoProjectCreate, VideoProjectUpdate
from app.security.authority import SecurityAuthority


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _windows_font_path() -> Path:
    windows_dir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    return windows_dir / "Fonts" / "Nirmala.ttc"


def _format_srt_time(seconds: float) -> str:
    ms = int((seconds - int(seconds)) * 1000)
    total = int(seconds)
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(scenes: list[dict]) -> str:
    lines: list[str] = []
    cursor = 0.0
    for idx, scene in enumerate(scenes, start=1):
        dur = float(scene.get("duration", 5))
        text = str(scene.get("narration") or scene.get("visual") or "").strip()
        if not text:
            continue
        lines.append(str(idx))
        lines.append(f"{_format_srt_time(cursor)} --> {_format_srt_time(cursor + dur)}")
        lines.append(text)
        lines.append("")
        cursor += dur
    return "\n".join(lines)


def _default_scenes(title: str, topic: str, total_seconds: int) -> list[dict]:
    chunk = max(4, total_seconds // 4)
    return [
        {
            "scene": 1,
            "duration": chunk,
            "visual": f"Bold dark HUD title card: {title}",
            "narration": f"Here's what most people miss about {topic or title}.",
        },
        {
            "scene": 2,
            "duration": chunk,
            "visual": "Screen capture / workflow diagram highlighting the problem",
            "narration": "Doing everything manually burns hours every single week.",
        },
        {
            "scene": 3,
            "duration": chunk,
            "visual": "ORBIT demo showing automated local-first execution",
            "narration": "With a simple local-first AI system, you automate the boring work at zero cost.",
        },
        {
            "scene": 4,
            "duration": max(4, total_seconds - chunk * 3),
            "visual": "Call to action card with handle and follow prompt",
            "narration": "Follow along for more builds, or DM me to automate your workflow.",
        },
    ]


class VideoService:
    def __init__(self, db: Session, router: IntelligenceRouter) -> None:
        self.db = db
        self.router = router
        self.settings = get_settings()
        self.security = SecurityAuthority(db)

    def list_projects(self) -> list[VideoProject]:
        return list(self.db.scalars(select(VideoProject).order_by(desc(VideoProject.updated_at))).all())

    def get_project(self, project_id: str) -> VideoProject | None:
        return self.db.get(VideoProject, project_id)

    def create_project(self, payload: VideoProjectCreate) -> VideoProject:
        decision = self.security.authorize(
            "video_script",
            resource_summary="video_project:new",
            payload=payload.model_dump(),
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        scenes = _default_scenes(payload.title, payload.topic or payload.title, payload.duration_seconds)
        project = VideoProject(
            title=payload.title.strip(),
            topic=payload.topic.strip(),
            platform=payload.platform,
            duration_seconds=payload.duration_seconds,
            language=payload.language,
            scenes_json=json.dumps(scenes),
            status="draft",
        )
        self.db.add(project)
        self.db.commit()
        self.db.refresh(project)
        return project

    def update_project(self, project_id: str, payload: VideoProjectUpdate) -> VideoProject | None:
        project = self.get_project(project_id)
        if not project:
            return None
        updates = payload.model_dump(exclude_unset=True, exclude_none=True)
        future_values = {
            "title": updates.get("title", project.title),
            "topic": updates.get("topic", project.topic),
            "platform": updates.get("platform", project.platform),
            "duration_seconds": updates.get("duration_seconds", project.duration_seconds),
            "language": updates.get("language", project.language),
            "script_text": updates.get("script_text", project.script_text),
            "scenes_json": updates.get("scenes_json", project.scenes_json),
            "status": updates.get("status", project.status),
        }
        decision = self.security.authorize(
            "video_script",
            resource_summary=f"video_project:{project.id}",
            payload=future_values,
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)
        for k, v in updates.items():
            setattr(project, k, v)
        self.db.commit()
        self.db.refresh(project)
        return project

    def delete_project(self, project_id: str, approval_id: str | None = None) -> bool:
        project = self.get_project(project_id)
        if not project:
            return False
        decision = self.security.authorize_delete("video_project", project_id, approval_id)
        if not decision.allowed:
            raise PermissionError(decision.reason)
        self.db.delete(project)
        self.db.commit()
        return True

    async def generate_script(self, project_id: str) -> VideoProject | None:
        project = self.get_project(project_id)
        if not project:
            return None

        decision = self.security.authorize(
            "video_script",
            resource_summary=f"video_project:{project.id}",
            payload={
                "title": project.title,
                "topic": project.topic,
                "platform": project.platform,
                "duration_seconds": project.duration_seconds,
                "language": project.language,
            },
            allow_daily_policy=False,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)

        scenes = _default_scenes(project.title, project.topic or project.title, project.duration_seconds)
        fallback_script = "\n\n".join(
            f"[Scene {s['scene']} — {s['duration']}s]\nVisual: {s['visual']}\nVoiceover: {s['narration']}"
            for s in scenes
        )
        messages = [
            {
                "role": "system",
                "content": (
                    f"You are a viral short-form video scriptwriter. Platform: {project.platform}. "
                    f"Target length: {project.duration_seconds}s. Language: {project.language}. "
                    "Write a punchy hook, crisp beats, and clear CTA."
                ),
            },
            {
                "role": "user",
                "content": f"Title: {project.title}\nTopic: {project.topic or project.title}",
            },
        ]
        routed = await self.router.generate_with_offline_fallback(
            messages, fallback_text=fallback_script, privacy_ceiling="cloud_allowed"
        )
        output_decision = self.security.authorize(
            "video_script",
            resource_summary=f"video_project:{project.id}",
            payload={"script_text": routed.result.text},
            allow_daily_policy=False,
        )
        if not output_decision.allowed:
            raise PermissionError(output_decision.reason)
        project.script_text = routed.result.text.strip()
        project.scenes_json = json.dumps(scenes)
        project.status = "scripted"
        self.db.commit()
        self.db.refresh(project)
        return project

    def get_srt(self, project_id: str) -> str | None:
        project = self.get_project(project_id)
        if not project:
            return None
        scenes = json.loads(project.scenes_json or "[]")
        return build_srt(scenes)

    def render_preview_mp4(self, project_id: str) -> VideoProject | None:
        """Render a real MP4 title/storyboard video locally using ffmpeg."""
        project = self.get_project(project_id)
        if not project:
            return None

        decision = self.security.authorize(
            "video_render",
            resource_summary=f"video_project:{project.id}",
            payload={
                "title": project.title,
                "topic": project.topic,
                "platform": project.platform,
                "duration_seconds": project.duration_seconds,
                "scenes_json": project.scenes_json,
            },
            allow_daily_policy=False,
            audit_on_allow=True,
        )
        if not decision.allowed:
            project.status = "failed"
            project.render_log = decision.reason
            self.db.commit()
            self.db.refresh(project)
            return project

        project.output_path = ""

        if not ffmpeg_available():
            project.status = "failed"
            project.render_log = "ffmpeg was not found on PATH."
            self.db.commit()
            self.db.refresh(project)
            return project

        font_path = _windows_font_path()
        if not font_path.is_file():
            project.status = "failed"
            project.render_log = f"Required Windows font was not found: {font_path}"
            self.db.commit()
            self.db.refresh(project)
            return project

        renders_dir = Path(self.settings.runtime_dir) / "renders"
        renders_dir.mkdir(parents=True, exist_ok=True)
        out_file = renders_dir / f"{project.id}.mp4"
        srt_file = renders_dir / f"{project.id}.srt"

        scenes = json.loads(project.scenes_json or "[]")
        srt_file.write_text(build_srt(scenes), encoding="utf-8")

        duration = max(3, min(int(project.duration_seconds), 15))
        is_vertical = project.platform in {"youtube_shorts", "instagram_reel"}
        size = "720x1280" if is_vertical else "1280x720"

        try:
            with TemporaryDirectory(prefix="orbit-text-", dir=renders_dir) as text_dir:
                temp_dir = Path(text_dir)
                brand_file = temp_dir / "brand.txt"
                title_file = temp_dir / "title.txt"
                font_file = temp_dir / "Nirmala.ttc"
                brand_file.write_text("ORBIT STUDIO", encoding="utf-8")
                title_file.write_text(project.title[:120], encoding="utf-8")
                shutil.copyfile(font_path, font_file)
                brand_ref = brand_file.relative_to(renders_dir).as_posix()
                title_ref = title_file.relative_to(renders_dir).as_posix()
                font_ref = font_file.relative_to(renders_dir).as_posix()

                cmd = [
                    "ffmpeg",
                    "-y",
                    "-f", "lavfi",
                    "-i", f"color=c=#080e1a:s={size}:d={duration}:r=24",
                    "-vf",
                    f"drawtext=fontfile='{font_ref}':textfile='{brand_ref}':expansion=none:"
                    "fontcolor=#22d3ee:fontsize=28:x=(w-text_w)/2:y=h*0.36,"
                    f"drawtext=fontfile='{font_ref}':textfile='{title_ref}':expansion=none:"
                    "fontcolor=#f8fafc:fontsize=34:x=(w-text_w)/2:y=(h-text_h)/2",
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart",
                    str(out_file),
                ]

                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    shell=False,
                    cwd=renders_dir,
                )
                if proc.returncode == 0 and out_file.is_file() and out_file.stat().st_size > 0:
                    project.status = "rendered"
                    project.output_path = str(out_file)
                    project.render_log = f"Rendered MP4 ({out_file.stat().st_size} bytes) + SRT captions."
                else:
                    fallback_cmd = [
                        "ffmpeg",
                        "-y",
                        "-f", "lavfi",
                        "-i", f"color=c=#080e1a:s={size}:d={duration}:r=24",
                        "-c:v", "libx264",
                        "-pix_fmt", "yuv420p",
                        str(out_file),
                    ]
                    proc2 = subprocess.run(
                        fallback_cmd,
                        capture_output=True,
                        text=True,
                        timeout=60,
                        shell=False,
                        cwd=renders_dir,
                    )
                    if proc2.returncode == 0 and out_file.is_file() and out_file.stat().st_size > 0:
                        project.status = "failed"
                        project.output_path = str(out_file)
                        detail = (proc.stderr or f"FFmpeg exited with code {proc.returncode}.")[-500:]
                        project.render_log = (
                            f"Title render failed ({detail}); only a blank canvas fallback was generated "
                            f"({out_file.stat().st_size} bytes)."
                        )
                    else:
                        project.status = "failed"
                        out_file.unlink(missing_ok=True)
                        project.output_path = ""
                        detail = proc2.stderr or proc.stderr or "FFmpeg returned no diagnostic output."
                        project.render_log = f"Title render and canvas fallback failed: {detail[-800:]}"
        except Exception as exc:
            project.status = "failed"
            project.output_path = ""
            project.render_log = str(exc)

        self.db.commit()
        self.db.refresh(project)
        return project
