from __future__ import annotations
import json
import subprocess
from pathlib import Path
from ..models import Job, JobStatus, OutputFile


def _probe_video(path: Path) -> dict:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,duration,codec_name",
        "-of", "json",
        str(path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        return {}
    try:
        return json.loads(result.stdout).get("streams", [{}])[0]
    except Exception:
        return {}


async def run(job: Job, ws_broadcast) -> Job:
    out = Path(job.output_path)
    outputs: list[OutputFile] = []
    qc = {"job_id": job.job_id, "checks": []}

    # ── video files ───────────────────────────────────────────────────────────
    for ratio, suffix in [("16:9", "16x9")]:
        for name in [f"final-{suffix}.mp4", f"final-{suffix}-captioned.mp4"]:
            p = out / name
            if not p.exists():
                if name == f"final-{suffix}.mp4":
                    qc["checks"].append({"file": name, "status": "missing"})
                continue

            size_mb = round(p.stat().st_size / 1_048_576, 2)
            probe = _probe_video(p)
            check = {
                "file": name,
                "status": "ok",
                "size_mb": size_mb,
                "width": probe.get("width"),
                "height": probe.get("height"),
                "duration_s": probe.get("duration"),
                "codec": probe.get("codec_name"),
            }
            if size_mb < 0.1:
                check["status"] = "warn"
                check["warning"] = "File suspiciously small"

            qc["checks"].append(check)
            outputs.append(OutputFile(filename=name, ratio=ratio, size_mb=size_mb))

            await ws_broadcast(job.job_id, {
                "type": "log", "step": 6, "label": "Review",
                "message": f"{name} — {size_mb} MB, {probe.get('width')}×{probe.get('height')}, {probe.get('duration')}s",
                "ts": job.updated_at.isoformat(),
            })

    # ── SRT + transcript ──────────────────────────────────────────────────────
    for fname in ("subtitles.srt", "transcript.txt"):
        p = out / fname
        if p.exists():
            size_mb = round(p.stat().st_size / 1_048_576, 4)
            outputs.append(OutputFile(filename=fname, size_mb=size_mb))
            qc["checks"].append({"file": fname, "status": "ok", "size_mb": size_mb})
            await ws_broadcast(job.job_id, {
                "type": "log", "step": 6, "label": "Review",
                "message": f"{fname} ready ({round(p.stat().st_size / 1024)}KB)",
                "ts": job.updated_at.isoformat(),
            })

    (out / "qc_report.json").write_text(json.dumps(qc, indent=2))
    job.outputs = outputs
    job.current_step = 6
    job.save()
    return job
