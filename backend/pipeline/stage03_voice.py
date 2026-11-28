from __future__ import annotations
import asyncio
import json
import re
from pathlib import Path
from ..models import Job, JobStatus
from ..config import settings


def _parse_brand(brand_path: Path) -> dict:
    result = {}
    for line in brand_path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([\w_]+):\s*(.+)$", line.strip())
        if m:
            val = m.group(2).split("#")[0].strip().strip('"\'')
            result[m.group(1)] = val
    return result


async def run(job: Job, ws_broadcast) -> Job:
    if not settings.elevenlabs_api_key:
        job.status = JobStatus.failed
        job.error_log = "ELEVENLABS_API_KEY not set."
        job.save()
        return job

    out = Path(job.output_path)
    script_path = out / "script.md"
    if not script_path.exists():
        job.status = JobStatus.failed
        job.error_log = "script.md not found — Stage 2 may have failed."
        job.save()
        return job

    brand = _parse_brand(Path(job.brand_spec))
    voice_id = brand.get("voice_id", "pNInz6obpgDQGcFmaJgB")
    stability = float(brand.get("voice_stability", 0.5))
    similarity = float(brand.get("voice_similarity", 0.75))

    # Strip ## slide-NN section headers before sending to TTS
    raw_script = script_path.read_text(encoding="utf-8")
    script_text = re.sub(r"^## slide-\d+\s*\n", "", raw_script, flags=re.MULTILINE).strip()

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 2, "label": "Voice",
        "message": f"Generating narration with ElevenLabs voice {voice_id}…",
        "ts": job.updated_at.isoformat(),
    })

    from elevenlabs.client import ElevenLabs
    from elevenlabs import VoiceSettings

    el = ElevenLabs(api_key=settings.elevenlabs_api_key)

    def _generate():
        chunks = el.text_to_speech.convert(
            voice_id=voice_id,
            text=script_text,
            model_id="eleven_multilingual_v2",
            voice_settings=VoiceSettings(
                stability=stability,
                similarity_boost=similarity,
            ),
        )
        return b"".join(chunks)

    audio_bytes = await asyncio.to_thread(_generate)

    narration_path = out / "narration.mp3"
    narration_path.write_bytes(audio_bytes)

    size_kb = round(narration_path.stat().st_size / 1024)

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 2, "label": "Voice",
        "message": f"Narration generated ({size_kb} KB). Running Scribe for word timestamps…",
        "ts": job.updated_at.isoformat(),
    })

    # Run Scribe to get word-level timestamps — saves scribe.json for stage 04
    def _scribe():
        resp = el.speech_to_text.convert(
            file=open(str(narration_path), "rb"),
            model_id="scribe_v1",
            timestamps_granularities=["word"],
        )
        words = []
        for w in (resp.words or []):
            words.append({
                "word": w.word,
                "start": float(w.start) if w.start is not None else 0.0,
                "end": float(w.end) if w.end is not None else 0.0,
                "type": w.type if hasattr(w, "type") else "word",
            })
        return {"words": words}

    try:
        scribe_data = await asyncio.to_thread(_scribe)
        (out / "scribe.json").write_text(json.dumps(scribe_data, indent=2))
        word_count = len([w for w in scribe_data["words"] if w.get("type") == "word"])
        await ws_broadcast(job.job_id, {
            "type": "log", "step": 2, "label": "Voice",
            "message": f"Scribe complete — {word_count} words timestamped.",
            "ts": job.updated_at.isoformat(),
        })
    except Exception as e:
        # Non-fatal — stage 04 falls back to proportional word-count timing
        await ws_broadcast(job.job_id, {
            "type": "log", "step": 2, "label": "Voice",
            "message": f"Scribe unavailable ({e!s:.80}), will use proportional timing.",
            "ts": job.updated_at.isoformat(),
        })

    job.current_step = 2
    job.save()

    return job
