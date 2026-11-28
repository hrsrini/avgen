from __future__ import annotations
import json
import re
import subprocess
from pathlib import Path
from ..models import Job, JobStatus


def _parse_script_segments(script_text: str, asset_names: list[str]) -> list[dict]:
    """
    Split script.md into one segment per ## slide-NN header.
    Falls back to proportional word-count split if no headers found.
    """
    pattern = r"^## slide-(\d+)\s*\n(.*?)(?=^## slide-\d+|\Z)"
    matches = list(re.finditer(pattern, script_text, re.MULTILINE | re.DOTALL))

    segments = []
    for m in matches:
        idx = int(m.group(1)) - 1  # 0-indexed
        text = m.group(2).strip()
        if idx < len(asset_names):
            segments.append({"index": idx, "asset": asset_names[idx], "text": text})

    # Fallback: no headers — split the script proportionally by asset count
    if not segments:
        words = script_text.split()
        per_slide = max(1, len(words) // max(len(asset_names), 1))
        for i, asset in enumerate(asset_names):
            start = i * per_slide
            end = start + per_slide if i < len(asset_names) - 1 else len(words)
            segments.append({"index": i, "asset": asset, "text": " ".join(words[start:end])})

    # Pad or trim to match asset count
    while len(segments) < len(asset_names):
        i = len(segments)
        segments.append({"index": i, "asset": asset_names[i], "text": ""})
    segments = segments[: len(asset_names)]

    return segments


def _assign_timing(segments: list[dict], scribe_path: Path, narration_path: Path) -> list[dict]:
    """
    Assign audio_start / audio_end to each segment.
    If scribe.json exists: allocate Scribe words proportionally to script word counts,
    then snap to exact word-boundary timestamps.
    If not: use ffprobe total duration with proportional word-count split.
    """
    word_counts = [max(1, len(s["text"].split())) for s in segments]
    total_seg_words = sum(word_counts)

    if scribe_path.exists():
        scribe_data = json.loads(scribe_path.read_text())
        scribe_words = [w for w in scribe_data.get("words", []) if w.get("type") == "word"]
    else:
        scribe_words = []

    if scribe_words:
        total_sw = len(scribe_words)
        timed = []
        word_idx = 0
        for i, (seg, wc) in enumerate(zip(segments, word_counts)):
            alloc = round(wc / total_seg_words * total_sw)
            end_idx = min(word_idx + max(alloc, 1), total_sw)
            if i == len(segments) - 1:
                end_idx = total_sw

            audio_start = float(scribe_words[word_idx]["start"]) if word_idx < total_sw else float(scribe_words[-1]["end"])
            audio_end = float(scribe_words[end_idx - 1]["end"]) if end_idx > 0 else audio_start + 5.0

            timed.append({
                **seg,
                "audio_start": round(audio_start, 3),
                "audio_end": round(audio_end, 3),
                "duration": round(audio_end - audio_start, 3),
            })
            word_idx = end_idx
        return timed

    # No Scribe — use ffprobe for total duration, then proportional split
    total_dur = 60.0
    if narration_path.exists():
        try:
            r = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "csv=p=0", str(narration_path)],
                capture_output=True, text=True, timeout=10,
            )
            total_dur = float(r.stdout.strip())
        except Exception:
            pass

    timed = []
    t = 0.0
    for seg, wc in zip(segments, word_counts):
        dur = round(wc / total_seg_words * total_dur, 3)
        timed.append({
            **seg,
            "audio_start": round(t, 3),
            "audio_end": round(t + dur, 3),
            "duration": dur,
        })
        t += dur
    return timed


async def run(job: Job, ws_broadcast) -> Job:
    out = Path(job.output_path)
    script_path = out / "script.md"
    manifest_path = out / "asset_manifest.json"

    if not script_path.exists() or not manifest_path.exists():
        job.status = JobStatus.failed
        job.error_log = "Missing script.md or asset_manifest.json for edit plan."
        job.save()
        return job

    script_text = script_path.read_text(encoding="utf-8")
    assets = json.loads(manifest_path.read_text())

    # stale manifest — re-scan
    if not assets:
        pkg = Path(job.package_path)
        assets_dir = pkg / "assets"
        if assets_dir.exists():
            assets = sorted([
                str(f) for f in assets_dir.iterdir()
                if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
            ])
            manifest_path.write_text(json.dumps(assets, indent=2))

    asset_names = [Path(a).name for a in assets]

    if not asset_names:
        job.status = JobStatus.failed
        job.error_log = "No image assets found. Add PNG/JPG slides to assets/ and re-upload the package."
        job.save()
        return job

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 3, "label": "Edit Plan",
        "message": f"Mapping {len(asset_names)} slides to Scribe timestamps…",
        "ts": job.updated_at.isoformat(),
    })

    segments = _parse_script_segments(script_text, asset_names)
    timed = _assign_timing(segments, out / "scribe.json", out / "narration.mp3")

    scenes = [
        {
            "scene": seg["index"] + 1,
            "asset": seg["asset"],
            "audio_start": seg["audio_start"],
            "audio_end": seg["audio_end"],
            "start_time": seg["audio_start"],
            "duration": seg["duration"],
            "narration_segment": seg["text"],
            "transition": "fade",
            "notes": "",
        }
        for seg in timed
    ]

    edit_plan = {
        "job_id": job.job_id,
        "scenes": scenes,
        "total_scenes": len(scenes),
        "assets_used": len(set(s["asset"] for s in scenes)),
    }
    (out / "edit_plan.json").write_text(json.dumps(edit_plan, indent=2))

    job.status = JobStatus.awaiting_approval
    job.current_step = 3
    job.save()

    total_dur = round(sum(s["duration"] for s in scenes), 1)
    await ws_broadcast(job.job_id, {
        "type": "log", "step": 3, "label": "Edit Plan",
        "message": f"Edit plan ready — {len(scenes)} scenes, {total_dur}s total. Awaiting approval.",
        "ts": job.updated_at.isoformat(),
    })

    return job
