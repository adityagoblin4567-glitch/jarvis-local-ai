"""Phase 1 (#10): Low-false-positive offline wake-word listener (openWakeWord ONNX).

Uses pre-trained `hey_jarvis` ONNX model + Silero VAD gating (`vad_threshold=0.5`)
to suppress ambient TV/music/conversation false triggers. Enforces a single-instance
Windows named Mutex and stays silent while Valorant is running.

Install (Windows Python 3.12+/3.13):
    pip install --no-deps "openwakeword>=0.5.0,<1"
    pip install onnxruntime sounddevice numpy scipy scikit-learn tqdm requests
"""
from __future__ import annotations

import argparse
import ctypes
import platform
import subprocess
import sys
import time
from pathlib import Path

from jarvis_config import JARVIS_DIR, LOGS_DIR, get_env, get_float, get_int

MUTEX_NAME = "Local\\JarvisWakeListenerMutex"


def _acquire_single_instance_mutex():
    if platform.system() != "Windows":
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return False
    # ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == 183:
        return False
    return handle  # keep reference alive until process exits


def _valorant_running() -> bool:
    from jarvis_utils import is_game_running
    return is_game_running()


def _log(line: str):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    msg = f"[{ts}] {line}"
    print(msg, flush=True)
    try:
        log_file = LOGS_DIR / "jarvis_wake.log"
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def _speak_async(text: str):
    if platform.system() != "Windows":
        return
    try:
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Rate = 1; $s.Speak('{text.replace(chr(39), '')}')"
        )
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except Exception:
        pass


def _launch_hud(fullscreen_mode: str = "fullscreen"):
    vbs = JARVIS_DIR / "launch_jarvis_hud.vbs"
    ps1 = JARVIS_DIR / "launch_jarvis_hud.ps1"
    if platform.system() != "Windows":
        _log("[DRY] Would launch HUD")
        return
    if vbs.exists():
        subprocess.Popen(["wscript.exe", str(vbs)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif ps1.exists():
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
             "-File", str(ps1), "-Mode", fullscreen_mode],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )


def run(threshold: float, vad_threshold: float, cooldown_sec: int, debug: bool, test_mode: bool):
    mutex_handle = _acquire_single_instance_mutex()
    if not mutex_handle:
        print("[IDUS WAKE] Another wake listener is already running. Exiting.", flush=True)
        return 0

    try:
        import numpy as np
        import sounddevice as sd
        import openwakeword
        from openwakeword.model import Model
    except ImportError as e:
        print(f"[ERROR] Missing dependency: {e}")
        print('Install with: pip install --no-deps "openwakeword>=0.5.0,<1" && pip install onnxruntime sounddevice numpy scipy scikit-learn tqdm requests')
        return 1

    custom_model = get_env("OWW_MODEL_PATH", "").strip()
    if custom_model and Path(custom_model).exists():
        wake_models = [custom_model]
        model_label = Path(custom_model).stem
    else:
        wake_models = ["hey_jarvis"]
        model_label = "hey_jarvis"
        # One-time download of shared ONNX model (no pre-trained 'hey_idus' exists in openWakeWord;
        # use jarvis_wake.ps1 for 'Hey Idus' / 'Wake up Idus' out of the box, or set OWW_MODEL_PATH).
        try:
            openwakeword.utils.download_models(model_names=wake_models)
        except TypeError:
            try:
                openwakeword.utils.download_models(wake_models)
            except Exception as e:
                _log(f"[WARN] download_models failed (using cached if present): {e}")

    model = Model(
        wakeword_models=wake_models,
        inference_framework="onnx",
        vad_threshold=vad_threshold,
    )

    SAMPLE_RATE = 16000
    CHUNK = 1280  # 80 ms frames required by openWakeWord
    last_trigger = 0.0

    _log(f"[IDUS WAKE] openWakeWord listening ({model_label}) | threshold={threshold:.2f} | vad={vad_threshold:.2f} | cooldown={cooldown_sec}s")
    if test_mode:
        print("[TEST MODE] Audio pipeline initialized successfully. Exiting.", flush=True)
        return 0

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=CHUNK) as stream:
        while True:
            audio, _overflow = stream.read(CHUNK)
            pcm = np.squeeze(audio)
            scores = model.predict(pcm)
            score = float(scores.get(model_label, 0.0))

            if debug and score >= 0.15:
                print(f"  {model_label} score={score:.3f}", flush=True)

            if score >= threshold:
                now = time.time()
                if (now - last_trigger) < cooldown_sec:
                    continue
                if _valorant_running():
                    if debug:
                        print("  [SILENCED] Valorant active", flush=True)
                    model.reset()
                    continue
                last_trigger = now
                model.reset()
                _log(f"[IDUS WAKE] TRIGGER '{model_label}' (score={score:.3f})")
                _speak_async("Idus online and ready.")
                _launch_hud()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--threshold", type=float, default=get_float("OWW_THRESHOLD", 0.72))
    ap.add_argument("--vad", type=float, default=get_float("OWW_VAD_THRESHOLD", 0.60))
    ap.add_argument("--cooldown", type=int, default=get_int("OWW_COOLDOWN_SEC", 8))
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    sys.exit(run(args.threshold, args.vad, args.cooldown, args.debug, args.self_test))


if __name__ == "__main__":
    main()
