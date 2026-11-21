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

    ratio_map = {"16:9": "16x9", "9:16": "9x16"}
    outputs = []
    qc = {"job_id": job.job_id, "checks": []}

    for ratio in job.formats:
        suffix = ratio_map.get(ratio, ratio.replace(":", "x"))
        final = out / f"final-{suffix}.mp4"

        if not final.exists():
            qc["checks"].append({"file": final.name, "status": "missing"})
            continue

        size_mb = round(final.stat().st_size / 1_048_576, 2)
        probe = _probe_video(final)

        check = {
            "file": final.name,
            "status": "ok",
            "size_mb": size_mb,
            "width": probe.get("width"),
            "height": probe.get("height"),
            "duration_s": probe.get("duration"),
            "codec": probe.get("codec_name"),
        }

        # basic sanity checks
        if size_mb < 0.1:
            check["status"] = "warn"
            check["warning"] = "File suspiciously small"

        qc["checks"].append(check)
        outputs.append(OutputFile(
            filename=final.name,
            ratio=ratio,
            ready=True,
            size_mb=size_mb,
        ))

        await ws_broadcast(job.job_id, {
            "type": "log", "step": 6, "label": "Review",
            "message": f"{final.name} — {size_mb} MB, {probe.get('width')}x{probe.get('height')}",
            "ts": job.updated_at.isoformat(),
        })

    (out / "qc_report.json").write_text(json.dumps(qc, indent=2))

    job.outputs = outputs
    job.current_step = 6
    job.save()

    return job
