from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# Strict allowlist of Windows applications ORBIT may launch after user approval.
ALLOWED_APPS: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "vscode": ["code"],
    "terminal": ["wt.exe"],
    "paint": ["mspaint.exe"],
    "task_manager": ["taskmgr.exe"],
    "settings": [],
}


def list_allowed_apps() -> list[str]:
    return sorted(ALLOWED_APPS.keys())


def launch_application(app_key: str) -> dict:
    key = app_key.strip().lower()
    if key not in ALLOWED_APPS:
        raise ValueError(
            f"Application '{app_key}' is not in the allowlist. Allowed: {', '.join(list_allowed_apps())}"
        )

    if key == "settings":
        if os.name != "nt":
            raise OSError("Windows Settings can only be launched on Windows.")
        os.startfile("ms-settings:")
        return {"launched": key, "executable": "ms-settings:"}

    command = ALLOWED_APPS[key]
    binary = command[0]
    resolved = shutil.which(binary)
    if resolved is None and not Path(binary).exists():
        # Fall back on Windows `start` only for allowlisted executables
        raise FileNotFoundError(f"Executable '{binary}' was not found on PATH.")

    subprocess.Popen(
        [resolved or binary, *command[1:]],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
    )
    return {"launched": key, "executable": resolved or binary}
