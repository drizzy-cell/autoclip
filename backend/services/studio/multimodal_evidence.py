"""Lightweight local audio/motion evidence for category-aware highlight ranking.

This is a ranking aid, not an event classifier: visual/semantic review remains
responsible for deciding what actually happened. FFmpeg is already a required
runtime, so this module adds no dependency or paid service.
"""
from __future__ import annotations

import math
import statistics
import subprocess
from pathlib import Path

from backend.services.studio.media_categories import Evidence, score_evidence
from backend.utils.ffmpeg_utils import get_ffmpeg_path


def _run(command: list[str], timeout: float) -> bytes:
    result = subprocess.run(command, check=True, capture_output=True, timeout=timeout)
    return result.stdout


def _audio_energy(video: Path, start: float, end: float) -> float:
    span = max(0.1, end - start)
    raw = _run([
        get_ffmpeg_path(), "-v", "error", "-ss", str(start), "-i", str(video),
        "-t", str(span), "-vn", "-ac", "1", "-ar", "8000",
        "-f", "s16le", "pipe:1",
    ], timeout=min(45, max(10, span * 1.5)))
    if len(raw) < 2:
        return 0.0
    import array
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) - len(raw) % 2])
    if not samples:
        return 0.0
    # Convert per-second RMS to a robust peak/median ratio, then normalize.
    per_second = []
    width = 8000
    for offset in range(0, len(samples), width):
        chunk = samples[offset:offset + width]
        if chunk:
            rms = math.sqrt(sum(value * value for value in chunk) / len(chunk))
            per_second.append(rms)
    if not per_second:
        return 0.0
    baseline = max(1.0, statistics.median(per_second))
    peak_ratio = max(per_second) / baseline
    absolute = max(per_second) / 32768
    return round(min(1.0, max(0.0, (min(peak_ratio, 5.0) - 1.0) / 4.0) * 0.7
                       + min(1.0, absolute * 3.0) * 0.3), 4)


def _visual_activity(video: Path, start: float, end: float) -> tuple[float, float]:
    span = max(0.1, end - start)
    raw = _run([
        get_ffmpeg_path(), "-v", "error", "-ss", str(start), "-i", str(video),
        "-t", str(span), "-vf", "fps=1,scale=80:45:flags=area,format=gray",
        "-an", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
    ], timeout=min(45, max(10, span * 1.5)))
    frame_size = 80 * 45
    frames = [raw[i:i + frame_size] for i in range(0, len(raw) - frame_size + 1, frame_size)]
    if len(frames) < 2:
        return 0.0, 0.0
    differences = []
    for previous, current in zip(frames, frames[1:]):
        differences.append(sum(abs(a - b) for a, b in zip(previous, current)) / (frame_size * 255))
    motion = min(1.0, statistics.mean(differences) * 3.0)
    # A scene cut is a large whole-frame change, not ordinary object movement.
    cuts = sum(value >= 0.28 for value in differences) / len(differences)
    return round(motion, 4), round(min(1.0, cuts * 2.0), 4)


def _speech_ratio(video: Path, start: float, end: float) -> float:
    """Optional local WebRTC VAD; absence of the optional runtime is a neutral signal."""
    from backend.core.optional_deps import safe_import_optional
    vad_module = safe_import_optional("webrtcvad", reason="multimodal_evidence_vad")
    if vad_module is None:
        return 0.0
    span = max(0.1, end - start)
    raw = _run([
        get_ffmpeg_path(), "-v", "error", "-ss", str(start), "-i", str(video),
        "-t", str(span), "-vn", "-ac", "1", "-ar", "16000",
        "-f", "s16le", "pipe:1",
    ], timeout=min(45, max(10, span * 1.5)))
    frame_bytes = 960  # 30 ms at 16 kHz, signed 16-bit mono.
    frames = [raw[i:i + frame_bytes] for i in range(0, len(raw) - frame_bytes + 1, frame_bytes)]
    if not frames:
        return 0.0
    detector = vad_module.Vad(2)
    voiced = sum(bool(detector.is_speech(frame, 16000)) for frame in frames)
    return round(voiced / len(frames), 4)


def measure_candidate(video: Path, start: float, end: float) -> Evidence:
    """Extract bounded local signals for one candidate interval."""
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
        raise ValueError("candidate bounds must be finite and increasing")
    try:
        speech = _speech_ratio(video, start, end)
    except (OSError, subprocess.SubprocessError, ValueError):
        speech = 0.0
    try:
        audio = _audio_energy(video, start, end)
    except (OSError, subprocess.SubprocessError, ValueError):
        audio = 0.0
    try:
        motion, cuts = _visual_activity(video, start, end)
    except (OSError, subprocess.SubprocessError, ValueError):
        motion, cuts = 0.0, 0.0
    return Evidence(speech=speech, audio_energy=audio, motion=motion, scene_change=cuts)


def rank_candidates(video: Path, events: list, audit: list[dict], category: str) -> tuple[list, list[dict]]:
    """Rank model-verified candidates with category priors and local media signals."""
    by_id = {item.get("id"): item for item in audit if isinstance(item, dict)}
    ranked = []
    for event in events:
        row = by_id.get(event.id, {})
        try:
            evidence = measure_candidate(video, event.start, event.end)
            semantic = (row.get("watch_score") or 0) / 100
            combined = Evidence(
                speech=evidence.speech,
                audio_energy=evidence.audio_energy,
                motion=evidence.motion,
                scene_change=evidence.scene_change,
                semantic=min(1.0, max(0.0, semantic)),
            )
            score = score_evidence(combined, category)
            ranked.append((score, event))
            row["local_evidence"] = {
                "audio_energy": combined.audio_energy,
                "motion": combined.motion,
                "scene_change": combined.scene_change,
            }
            row["multimodal_score"] = score
        except (OSError, subprocess.SubprocessError, ValueError):
            # Local evidence is advisory; never make a valid visual analysis fail.
            # Keep the fallback score in the audit record just like the normal path.
            score = score_evidence(
                {"semantic": (row.get("watch_score") or 0) / 100}, category
            )
            ranked.append((score, event))
            row["local_evidence"] = {"available": False}
            row["multimodal_score"] = score
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [event for _, event in ranked], audit
