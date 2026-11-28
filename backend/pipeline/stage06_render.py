from __future__ import annotations
import json
import re
import shutil
import subprocess
from pathlib import Path
from ..models import Job, JobStatus
from ..config import yaml_config

RENDER_SIZES = {
    "16:9": (1920, 1080),
}

FPS = 25
CROSSFADE = 0.5   # seconds of dissolve between slides


# ── ffmpeg helpers ─────────────────────────────────────────────────────────────

def _ffmpeg(*args) -> None:
    cmd = ["ffmpeg", "-loglevel", "error", "-y", *[str(a) for a in args]]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg error: {result.stderr[:600]}")


def _probe_duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=15,
    )
    try:
        return float(result.stdout.strip())
    except (ValueError, AttributeError):
        return 5.0


def _scale_vf(w: int, h: int) -> str:
    if h > w:
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
    )


# ── Ken Burns clip ─────────────────────────────────────────────────────────────

def _ken_burns_clip(
    frame_src: Path,
    duration: float,
    out: Path,
    w: int, h: int,
    vcodec: str, preset: str, crf: str, threads: str,
) -> None:
    """Encode a still image as a video clip with a subtle slow zoom-in."""
    n_frames = max(int(duration * FPS), 1)
    zoom_incr = round(0.08 / n_frames, 7)
    vf = (
        f"scale={int(w*1.15)}:{int(h*1.15)},"   # over-scale so zoom doesn't hit edges
        f"zoompan=z='min(zoom+{zoom_incr},1.08)'"
        f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={n_frames}:s={w}x{h}:fps={FPS}"
    )
    _ffmpeg(
        "-loop", "1", "-i", frame_src,
        "-vf", vf,
        "-vframes", str(n_frames),
        "-c:v", vcodec, "-preset", "fast",   # fast encode — xfade re-encodes at quality
        "-crf", crf, "-threads", threads, "-pix_fmt", "yuv420p",
        out,
    )


# ── xfade assembly ─────────────────────────────────────────────────────────────

def _xfade_assemble(
    clips: list[Path],
    durations: list[float],
    out: Path,
    vcodec: str, preset: str, crf: str, threads: str,
) -> None:
    """Assemble clips with dissolve crossfades into a single video-only file."""
    if len(clips) == 1:
        shutil.copy(clips[0], out)
        return

    args = ["ffmpeg", "-loglevel", "error", "-y"]
    for c in clips:
        args.extend(["-i", str(c)])

    # Build xfade filter chain
    # offset[i] = sum(durations[0:i+1]) - (i+1) * CROSSFADE
    parts = []
    prev = "[0:v]"
    cum_offset = 0.0
    for i in range(len(clips) - 1):
        overlap = min(CROSSFADE, durations[i] * 0.4, durations[i + 1] * 0.4)
        cum_offset += durations[i] - overlap
        out_label = "[vout]" if i == len(clips) - 2 else f"[v{i + 1}]"
        parts.append(
            f"{prev}[{i + 1}:v]xfade=transition=fade"
            f":duration={overlap:.3f}:offset={cum_offset:.3f}{out_label}"
        )
        prev = out_label

    args += [
        "-filter_complex", ";".join(parts),
        "-map", "[vout]",
        "-c:v", vcodec, "-preset", preset, "-crf", crf,
        "-threads", threads, "-pix_fmt", "yuv420p",
        str(out),
    ]
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"xfade assembly failed: {result.stderr[:600]}")


# ── SRT / transcript / chapters ────────────────────────────────────────────────

def _srt_time(secs: float) -> str:
    ms = int((secs % 1) * 1000)
    s = int(secs) % 60
    m = int(secs) // 60 % 60
    h = int(secs) // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _gen_srt(edit_plan: dict, out_path: Path) -> None:
    """One SRT entry per sentence, timing proportional to word count within each scene."""
    entries = []
    idx = 1
    for scene in edit_plan["scenes"]:
        a_start = float(scene.get("audio_start", scene.get("start_time", 0)))
        a_end = float(scene.get("audio_end", a_start + scene.get("duration", 3)))
        text = scene.get("narration_segment", "").strip()
        if not text:
            continue
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
        if not sentences:
            sentences = [text]
        word_counts = [max(1, len(s.split())) for s in sentences]
        total_w = sum(word_counts)
        t = a_start
        for i, (sent, wc) in enumerate(zip(sentences, word_counts)):
            dur = (a_end - a_start) * wc / total_w
            s_end = t + dur if i < len(sentences) - 1 else a_end
            entries.append((idx, t, s_end, sent))
            idx += 1
            t = s_end
    lines = []
    for num, s, e, text in entries:
        lines += [str(num), f"{_srt_time(s)} --> {_srt_time(e)}", text, ""]
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _gen_transcript(edit_plan: dict, out_path: Path) -> None:
    segments = [s.get("narration_segment", "") for s in edit_plan["scenes"]]
    out_path.write_text("\n\n".join(segments), encoding="utf-8")


def _gen_chapters(edit_plan: dict, out_path: Path) -> None:
    lines = [";FFMETADATA1\n"]
    for scene in edit_plan["scenes"]:
        start_ms = int(float(scene.get("audio_start", scene.get("start_time", 0))) * 1000)
        end_ms = int(float(scene.get("audio_end", start_ms / 1000 + scene.get("duration", 3))) * 1000)
        words = scene.get("narration_segment", "").split()
        title = " ".join(words[:6]) + ("…" if len(words) > 6 else "")
        lines.append(f"\n[CHAPTER]\nTIMEBASE=1/1000\nSTART={start_ms}\nEND={end_ms}\ntitle={title}\n")
    out_path.write_text("".join(lines), encoding="utf-8")


# ── main render function ───────────────────────────────────────────────────────

def _build_video_for_ratio(
    job: Job,
    edit_plan: dict,
    brand_manifest: dict,
    ratio: str,
    out: Path,
    srt_path: Path,
) -> Path:
    w, h = RENDER_SIZES[ratio]
    scenes = edit_plan["scenes"]
    frames_dir = out / "frames"

    crf     = str(yaml_config.get("crf", 18))
    preset  = yaml_config.get("preset", "slow")
    vcodec  = yaml_config.get("video_codec", "libx264")
    acodec  = yaml_config.get("audio_codec", "aac")
    threads = str(yaml_config.get("ffmpeg_threads", 4))
    bg_db   = str(yaml_config.get("bg_music_db", -18))
    lufs    = str(yaml_config.get("audio_lufs", -14))

    suffix = ratio.replace(":", "x")
    slide_clips: list[Path] = []
    clip_durations: list[float] = []

    # 1 — build one Ken Burns clip per scene
    for scene in scenes:
        scene_num = scene["scene"]
        duration = float(scene.get("duration", 3))
        frame_src = frames_dir / f"scene_{scene_num:03d}.png"
        if not frame_src.exists():
            frame_src = frames_dir / "title_card.png"

        clip_out = out / f"clip_{scene_num:03d}_{suffix}.mp4"
        _ken_burns_clip(frame_src, duration, clip_out, w, h, vcodec, preset, crf, threads)
        slide_clips.append(clip_out)
        clip_durations.append(duration)

    # 2 — optional branded intro / outro (video files only)
    if brand_manifest.get("has_intro") and brand_manifest.get("intro_path"):
        intro_clip = out / f"intro_{suffix}.mp4"
        _ffmpeg(
            "-i", brand_manifest["intro_path"],
            "-vf", _scale_vf(w, h),
            "-c:v", vcodec, "-preset", preset, "-crf", crf,
            "-threads", threads, "-pix_fmt", "yuv420p",
            intro_clip,
        )
        slide_clips.insert(0, intro_clip)
        clip_durations.insert(0, _probe_duration(intro_clip))

    if brand_manifest.get("has_outro") and brand_manifest.get("outro_path"):
        outro_clip = out / f"outro_{suffix}.mp4"
        _ffmpeg(
            "-i", brand_manifest["outro_path"],
            "-vf", _scale_vf(w, h),
            "-c:v", vcodec, "-preset", preset, "-crf", crf,
            "-threads", threads, "-pix_fmt", "yuv420p",
            outro_clip,
        )
        slide_clips.append(outro_clip)
        clip_durations.append(_probe_duration(outro_clip))

    # 3 — assemble with crossfade dissolves
    video_only = out / f"video_only_{suffix}.mp4"
    _xfade_assemble(slide_clips, clip_durations, video_only, vcodec, preset, crf, threads)

    # 4 — mux narration (+ optional background music)
    narration = out / "narration.mp3"
    premux = out / f"premux_{suffix}.mp4"
    bg_music = brand_manifest.get("bg_music")

    if bg_music and Path(bg_music).exists():
        _ffmpeg(
            "-i", video_only,
            "-i", narration,
            "-stream_loop", "-1", "-i", bg_music,
            "-filter_complex",
            f"[1:a]loudnorm=I={lufs}[narr];"
            f"[2:a]volume={bg_db}dB[bg];"
            f"[narr][bg]amix=inputs=2:duration=first[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", acodec, "-shortest",
            premux,
        )
    else:
        _ffmpeg(
            "-i", video_only,
            "-i", narration,
            "-filter_complex", f"[1:a]loudnorm=I={lufs}[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", acodec, "-shortest",
            premux,
        )

    # 5 — inject chapter metadata
    chapters_path = out / "chapters.txt"
    _gen_chapters(edit_plan, chapters_path)
    final = out / f"final-{suffix}.mp4"
    _ffmpeg("-i", premux, "-i", chapters_path, "-map_metadata", "1", "-c", "copy", final)
    premux.unlink(missing_ok=True)
    video_only.unlink(missing_ok=True)

    # 6 — optional caption burn-in (captions: burn in brand.md)
    if brand_manifest.get("captions") == "burn" and srt_path.exists():
        font_size = brand_manifest.get("subtitle_font_size", 28)
        position  = brand_manifest.get("subtitle_position", "bottom")
        alignment = 2 if position == "bottom" else 8
        force_style = (
            f"FontSize={font_size},PrimaryColour=&H00FFFFFF,"
            f"BackColour=&H80000000,OutlineColour=&H00000000,"
            f"Alignment={alignment},MarginV=30"
        )
        captioned = out / f"final-{suffix}-captioned.mp4"
        _ffmpeg(
            "-i", final,
            "-vf", f"subtitles={str(srt_path)}:force_style='{force_style}'",
            "-c:v", vcodec, "-preset", "fast", "-crf", crf,
            "-c:a", "copy",
            captioned,
        )

    return final


# ── stage entry point ──────────────────────────────────────────────────────────

async def run(job: Job, ws_broadcast) -> Job:
    out = Path(job.output_path)

    plan_path  = out / "edit_plan.json"
    brand_path = out / "brand_manifest.json"
    narration  = out / "narration.mp3"

    for p in (plan_path, brand_path, narration):
        if not p.exists():
            job.status = JobStatus.failed
            job.error_log = f"Required file missing for render: {p.name}"
            job.save()
            return job

    edit_plan      = json.loads(plan_path.read_text())
    brand_manifest = json.loads(brand_path.read_text())

    import asyncio
    valid_formats = [r for r in job.formats if r in RENDER_SIZES]
    if not valid_formats:
        job.status = JobStatus.failed
        job.error_log = f"No valid output formats. Got {job.formats}, expected {list(RENDER_SIZES)}"
        job.save()
        return job

    # generate SRT + transcript once (format-agnostic)
    srt_path = out / "subtitles.srt"
    _gen_srt(edit_plan, srt_path)
    _gen_transcript(edit_plan, out / "transcript.txt")

    for ratio in valid_formats:
        await ws_broadcast(job.job_id, {
            "type": "log", "step": 5, "label": "Render",
            "message": f"Rendering {ratio} with Ken Burns + crossfades…",
            "ts": job.updated_at.isoformat(),
        })
        try:
            final = await asyncio.to_thread(
                _build_video_for_ratio,
                job, edit_plan, brand_manifest, ratio, out, srt_path,
            )
        except RuntimeError as e:
            job.status = JobStatus.failed
            job.error_log = str(e)
            job.save()
            return job

        await ws_broadcast(job.job_id, {
            "type": "log", "step": 5, "label": "Render",
            "message": f"{ratio} complete → {final.name}",
            "ts": job.updated_at.isoformat(),
        })

    job.current_step = 5
    job.save()
    return job
