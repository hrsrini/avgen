from __future__ import annotations
import json
import subprocess
import tempfile
from pathlib import Path
from ..models import Job, JobStatus
from ..config import yaml_config


RENDER_SIZES = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
}


def _ffmpeg(*args) -> None:
    cmd = ["ffmpeg", "-loglevel", "error", "-y", *[str(a) for a in args]]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg error: {result.stderr[:500]}")


def _build_video_for_ratio(
    job: Job,
    edit_plan: dict,
    brand_manifest: dict,
    ratio: str,
    out: Path,
) -> Path:
    w, h = RENDER_SIZES[ratio]
    scenes = edit_plan["scenes"]
    frames_dir = out / "frames"

    crf = str(yaml_config.get("crf", 18))
    preset = yaml_config.get("preset", "slow")
    vcodec = yaml_config.get("video_codec", "libx264")
    acodec = yaml_config.get("audio_codec", "aac")
    threads = str(yaml_config.get("ffmpeg_threads", 4))

    suffix = ratio.replace(":", "x")
    concat_file = out / f"concat_{suffix}.txt"
    slide_clips = []

    # build one clip per scene
    for scene in scenes:
        scene_num = scene["scene"]
        duration = float(scene.get("duration", 3))
        frame_src = frames_dir / f"scene_{scene_num:03d}.png"
        clip_out = out / f"clip_{scene_num:03d}_{suffix}.mp4"

        if not frame_src.exists():
            frame_src = frames_dir / "title_card.png"

        _ffmpeg(
            "-loop", "1",
            "-i", frame_src,
            "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
            "-t", str(duration),
            "-r", "25",
            "-c:v", vcodec,
            "-preset", preset,
            "-crf", crf,
            "-threads", threads,
            "-pix_fmt", "yuv420p",
            clip_out,
        )
        slide_clips.append(clip_out)

    # intro card
    intro_clip = out / f"intro_{suffix}.mp4"
    if brand_manifest.get("has_intro") and brand_manifest.get("intro_path"):
        _ffmpeg(
            "-i", brand_manifest["intro_path"],
            "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
            "-c:v", vcodec, "-preset", preset, "-crf", crf,
            "-threads", threads, "-pix_fmt", "yuv420p",
            intro_clip,
        )
        slide_clips.insert(0, intro_clip)
    else:
        title_card = frames_dir / "title_card.png"
        _ffmpeg(
            "-loop", "1", "-i", title_card,
            "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
            "-t", "3", "-r", "25",
            "-c:v", vcodec, "-preset", preset, "-crf", crf,
            "-threads", threads, "-pix_fmt", "yuv420p",
            intro_clip,
        )
        slide_clips.insert(0, intro_clip)

    # outro card
    outro_duration = brand_manifest.get("outro_duration", 5)
    outro_clip = out / f"outro_{suffix}.mp4"
    if brand_manifest.get("has_outro") and brand_manifest.get("outro_path"):
        _ffmpeg(
            "-i", brand_manifest["outro_path"],
            "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
            "-c:v", vcodec, "-preset", preset, "-crf", crf,
            "-threads", threads, "-pix_fmt", "yuv420p",
            outro_clip,
        )
    else:
        outro_card = frames_dir / "outro_card.png"
        _ffmpeg(
            "-loop", "1", "-i", outro_card,
            "-vf", f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
            "-t", str(outro_duration), "-r", "25",
            "-c:v", vcodec, "-preset", preset, "-crf", crf,
            "-threads", threads, "-pix_fmt", "yuv420p",
            outro_clip,
        )
    slide_clips.append(outro_clip)

    # concat all clips (video only)
    lines = "".join(f"file '{p}'\n" for p in slide_clips)
    concat_file.write_text(lines)
    video_only = out / f"video_only_{suffix}.mp4"
    _ffmpeg(
        "-f", "concat", "-safe", "0",
        "-i", concat_file,
        "-c", "copy",
        video_only,
    )

    # mux with narration
    narration = out / "narration.mp3"
    final = out / f"final-{suffix}.mp4"

    bg_music = brand_manifest.get("bg_music")
    bg_db = str(yaml_config.get("bg_music_db", -18))
    lufs = str(yaml_config.get("audio_lufs", -14))

    if bg_music and Path(bg_music).exists():
        _ffmpeg(
            "-i", video_only,
            "-i", narration,
            "-stream_loop", "-1", "-i", bg_music,
            "-filter_complex",
            f"[1:a]loudnorm=I={lufs}[narr];"
            f"[2:a]volume={bg_db}dB[bg];"
            f"[narr][bg]amix=inputs=2:duration=first[aout]",
            "-map", "0:v",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", acodec,
            "-shortest",
            final,
        )
    else:
        _ffmpeg(
            "-i", video_only,
            "-i", narration,
            "-filter_complex", f"[1:a]loudnorm=I={lufs}[aout]",
            "-map", "0:v",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", acodec,
            "-shortest",
            final,
        )

    return final


async def run(job: Job, ws_broadcast) -> Job:
    out = Path(job.output_path)

    plan_path = out / "edit_plan.json"
    brand_path = out / "brand_manifest.json"
    narration = out / "narration.mp3"

    for p in (plan_path, brand_path, narration):
        if not p.exists():
            job.status = JobStatus.failed
            job.error_log = f"Required file missing for render: {p.name}"
            job.save()
            return job

    edit_plan = json.loads(plan_path.read_text())
    brand_manifest = json.loads(brand_path.read_text())

    import asyncio
    valid_formats = [r for r in job.formats if r in RENDER_SIZES]
    if not valid_formats:
        job.status = JobStatus.failed
        job.error_log = f"No valid output formats found. Got {job.formats}, expected values like '16:9' or '9:16'."
        job.save()
        return job

    for ratio in valid_formats:
        await ws_broadcast(job.job_id, {
            "type": "log", "step": 5, "label": "Render",
            "message": f"Rendering {ratio}…",
            "ts": job.updated_at.isoformat(),
        })
        try:
            final = await asyncio.to_thread(
                _build_video_for_ratio, job, edit_plan, brand_manifest, ratio, out
            )
        except RuntimeError as e:
            job.status = JobStatus.failed
            job.error_log = str(e)
            job.save()
            return job

        await ws_broadcast(job.job_id, {
            "type": "log", "step": 5, "label": "Render",
            "message": f"{ratio} rendered → {final.name}",
            "ts": job.updated_at.isoformat(),
        })

    job.current_step = 5
    job.save()
    return job
