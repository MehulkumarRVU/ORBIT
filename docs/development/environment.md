# ORBIT Development Environment Audit

Verified on: 2026-12-29

## Hardware

| Component | Detected |
|---|---|
| OS | Windows 11 |
| CPU | Intel(R) Core(TM) i5-10210U CPU @ 1.60GHz (8 logical processors) |
| RAM | 16 GB (15.79 GB usable) |
| GPU | Intel(R) UHD Graphics (1 GB VRAM — CPU-friendly inference) |

## Installed Tools

| Tool | Version / Status |
|---|---|
| Git | `2.52.0.windows.1` |
| Node.js | `v24.12.0` |
| npm | `11.6.2` |
| Python | `3.13` (used for backend `.venv`) & `3.14.2` |
| Rust (`rustc`) | `1.93.0 (254b59607 2026-01-19)` |
| Cargo | `1.93.0 (083ac5135 2025-12-15)` |
| Ollama | `0.40.26` |
| FFmpeg | `ffmpeg-9.1-full_build` (`Gyan.FFmpeg` via WinGet) |

## Local AI Models (Ollama)

| Model | Size | Notes |
|---|---|---|
| `qwen2.5-coder:7b` (`latest`) | 4.7 GB | Pre-installed, used as default local model |

Recommendation: For faster CPU responses on 16 GB RAM, `qwen2.5:3b` can also be pulled optionally (`ollama pull qwen2.5:3b`), and ORBIT auto-detects all installed Ollama models.
