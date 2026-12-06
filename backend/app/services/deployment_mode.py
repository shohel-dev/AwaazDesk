"""Deployment mode (Mode A central vs Mode B local) and hardware budget profiler."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from typing import Any

from pydantic import BaseModel

from app.config import Settings


class HardwareProfile(BaseModel):
    """Actual detected workstation/server compute resources."""

    os_name: str
    cpu_model: str
    physical_cores: int
    logical_cores: int
    total_ram_gb: float
    available_ram_gb: float
    gpu_detected: bool
    gpu_name: str | None = None
    vram_gb: float | None = None
    tier: str


def detect_hardware_profile() -> HardwareProfile:
    """Inspect CPU, RAM, and GPU safely without downloading or loading any models."""
    logical = os.cpu_count() or 2
    physical = max(1, logical // 2)
    cpu_model = platform.processor() or "Unknown CPU"
    total_ram_gb = 4.0
    free_ram_gb = 1.0
    gpu_name: str | None = None
    gpu_detected = False
    vram_gb: float | None = None

    if platform.system() == "Windows" and shutil.which("powershell"):
        try:
            ps_cmd = (
                "$cpu=(Get-CimInstance Win32_Processor | Select-Object -First 1);"
                "$cs=(Get-CimInstance Win32_ComputerSystem);"
                "$os=(Get-CimInstance Win32_OperatingSystem);"
                "$gpu=(Get-CimInstance Win32_VideoController | Select-Object -First 1);"
                "Write-Output ($cpu.Name + '|' + $cpu.NumberOfCores + '|' + $cpu.NumberOfLogicalProcessors + '|' + "
                "[math]::Round($cs.TotalPhysicalMemory/1GB,2) + '|' + [math]::Round($os.FreePhysicalMemory/1MB,2) + '|' + "
                "$gpu.Name + '|' + [math]::Round($gpu.AdapterRAM/1GB,2))"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            line = (res.stdout or "").strip().splitlines()[-1] if res.stdout else ""
            parts = line.split("|")
            if len(parts) >= 7:
                cpu_model = parts[0].strip() or cpu_model
                physical = int(parts[1] or physical)
                logical = int(parts[2] or logical)
                total_ram_gb = float(parts[3] or total_ram_gb)
                free_ram_gb = float(parts[4] or free_ram_gb)
                gpu_name = parts[5].strip() or None
                raw_vram = float(parts[6] or 0.0)
                if gpu_name and any(v in gpu_name.upper() for v in ("NVIDIA", "RADEON RX", "RTX", "GTX", "TESLA", "A10", "L4")):
                    gpu_detected = True
                    vram_gb = raw_vram if raw_vram > 0 else None
        except Exception:
            pass

    if gpu_detected and (vram_gb or 0.0) >= 8.0 and total_ram_gb >= 16.0:
        tier = "gpu_capable"
    elif total_ram_gb >= 16.0 and logical >= 8:
        tier = "mid_cpu"
    else:
        tier = "low_end_cpu"

    return HardwareProfile(
        os_name=f"{platform.system()} {platform.release()}",
        cpu_model=cpu_model,
        physical_cores=physical,
        logical_cores=logical,
        total_ram_gb=total_ram_gb,
        available_ram_gb=free_ram_gb,
        gpu_detected=gpu_detected,
        gpu_name=gpu_name,
        vram_gb=vram_gb,
        tier=tier,
    )


def evaluate_deployment_mode(settings: Settings, hw: HardwareProfile | None = None) -> dict[str, Any]:
    """Select Mode A (central) or Mode B (local) recommendations respecting resource budgets."""
    profile = hw or detect_hardware_profile()
    mode = settings.deployment_mode.lower().strip()
    if mode not in ("central", "local"):
        mode = "central"

    budget_gb = max(0.5, min(settings.local_max_ram_budget_gb, profile.total_ram_gb * 0.6))

    if mode == "central":
        return {
            "deployment_mode": "central",
            "mode_label": "Mode A: Cloud / Central Inference (Primary)",
            "hardware": profile.model_dump(),
            "local_model_download_blocked": True,
            "recommended_stack": {
                "asr": "Sarvam Saaras (Indian + code-mix) or Central Faster-Whisper/Qwen3-ASR",
                "llm": "Configured Central LLM / Gemini API",
                "tts": "Sarvam Bulbul v4 Flash / Central Maya 2 Native / Browser Fallback",
                "telephony": "LiveKit Agents SIP (or Local WebRTC/SIP Simulator)",
            },
            "note": (
                "Client PC runs only the lightweight dashboard and gateway; heavy ASR/LLM/TTS "
                "inference is offloaded to configured central services."
            ),
        }

    # Mode B: Local / private inference with strict resource-budget gating
    if profile.gpu_detected and (profile.vram_gb or 0.0) >= 6.0 and budget_gb >= 6.0:
        local_asr = "faster-whisper-small-int8 (~2 GB VRAM)"
        local_tts = "piper-cpu (~0.3 GB RAM)"
        reduced_capability = False
        reason = "Dedicated GPU within resource budget supports local INT8 Whisper + Piper."
    elif budget_gb >= 2.0 and profile.total_ram_gb >= 7.0:
        local_asr = "faster-whisper-tiny-int8 (~1 GB RAM, CPU-only; higher latency)"
        local_tts = "piper-cpu (~0.25 GB RAM) or browser-speech-synthesis"
        reduced_capability = True
        reason = (
            f"Low-end CPU tier ({profile.total_ram_gb} GB RAM, no dedicated GPU). "
            "Large models (Qwen3-ASR-1.7B, Whisper large-v3, Maya 2 Native) are blocked to prevent OOM."
        )
    else:
        local_asr = "browser-webspeech-fallback (local ASR disabled due to RAM budget)"
        local_tts = "browser-speech-synthesis"
        reduced_capability = True
        reason = "Insufficient free RAM budget for local neural models; falling back to browser speech."

    return {
        "deployment_mode": "local",
        "mode_label": "Mode B: Local / Private Inference (Hardware-Gated)",
        "hardware": profile.model_dump(),
        "max_ram_budget_gb": round(budget_gb, 2),
        "reduced_capability": reduced_capability,
        "selected_local_asr": local_asr,
        "selected_local_tts": local_tts,
        "note": reason,
    }
