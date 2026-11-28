from __future__ import annotations
import re
from pathlib import Path
from ..models import Job, JobStatus


async def run(job: Job, ws_broadcast) -> Job:
    pkg = Path(job.package_path)

    # validate required files
    for required in ("brief.md", "brand.md"):
        if not (pkg / required).exists():
            job.status = JobStatus.failed
            job.error_log = f"Missing required file: {required}"
            job.save()
            return job

    assets_dir = pkg / "assets"
    if not assets_dir.exists():
        assets_dir.mkdir()

    images = sorted([
        f for f in assets_dir.iterdir()
        if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
    ])

    if not images:
        job.status = JobStatus.failed
        job.error_log = (
            "No image files found in assets/. "
            "Export your slides as PNG files (named slide-01.png, slide-02.png, etc.) "
            "and re-upload the package zip."
        )
        job.save()
        return job

    # read brief for asset_sequence
    brief_text = (pkg / "brief.md").read_text(encoding="utf-8")
    sequence_match = re.search(r"^asset_sequence:\s*(.+)$", brief_text, re.MULTILINE)
    sequence_val = sequence_match.group(1).strip() if sequence_match else "auto"

    # write asset manifest to output dir
    out = Path(job.output_path)
    out.mkdir(parents=True, exist_ok=True)

    if sequence_val.lower() == "auto":
        ordered = images
    else:
        names = [n.strip().strip("[]'\"") for n in sequence_val.split(",")]
        ordered = [assets_dir / n for n in names if (assets_dir / n).exists()]

    manifest = [str(p) for p in ordered]
    import json
    (out / "asset_manifest.json").write_text(json.dumps(manifest, indent=2))

    job.current_step = 0
    job.save()

    await ws_broadcast(job.job_id, {
        "type": "log",
        "step": 0,
        "label": "Ingest",
        "message": f"Package validated. {len(images)} asset(s) found.",
        "ts": job.updated_at.isoformat(),
    })

    return job
