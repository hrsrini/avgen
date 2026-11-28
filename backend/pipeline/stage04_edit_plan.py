from __future__ import annotations
import json
import re
from pathlib import Path
from ..models import Job, JobStatus
from ..config import settings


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

    # stale manifest — re-scan assets folder directly
    if not assets:
        pkg = Path(job.package_path)
        assets_dir = pkg / "assets"
        if assets_dir.exists():
            assets = sorted([
                str(f) for f in assets_dir.iterdir()
                if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
            ])
            manifest_path.write_text(json.dumps(assets, indent=2))

    if not settings.anthropic_api_key:
        job.status = JobStatus.failed
        job.error_log = "ANTHROPIC_API_KEY not set — cannot generate edit plan."
        job.save()
        return job

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 3, "label": "Edit Plan",
        "message": f"Building edit plan for {len(assets)} asset(s)…",
        "ts": job.updated_at.isoformat(),
    })

    asset_names = [Path(a).name for a in assets]

    if not asset_names:
        job.status = JobStatus.failed
        job.error_log = "No image assets found. Add PNG/JPG slides to assets/ and re-upload the package."
        job.save()
        return job

    import anthropic
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    asset_list_str = "\n".join(f"  {i+1}. {name}" for i, name in enumerate(asset_names))

    prompt = f"""You are a video editor. Create a scene-by-scene edit plan mapping narration segments to visual assets.

NARRATION SCRIPT:
{script_text}

AVAILABLE ASSETS — you MUST use ONLY these exact filenames, no others:
{asset_list_str}

Rules:
- The "asset" field must be EXACTLY one of the filenames listed above — copy it character for character
- Do NOT invent placeholder names like PLACEHOLDER_X — use the real filenames
- Distribute scenes evenly: {len(asset_names)} assets, so roughly one asset per scene
- scene: integer (1-indexed)
- asset: exact filename from the list above
- start_time: float seconds from start
- duration: float seconds this asset is shown
- narration_segment: the script text spoken during this scene
- transition: "fade" or "cut"
- notes: brief description of what this scene shows

Return ONLY a valid JSON array — no markdown fences, no explanation.
"""

    import asyncio
    message = await asyncio.to_thread(
        client.messages.create,
        model="claude-haiku-4-5-20251001",
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )

    raw = message.content[0].text.strip()
    # strip markdown fences if model added them anyway
    raw = re.sub(r"^```[a-z]*\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)

    try:
        plan = json.loads(raw)
    except json.JSONDecodeError as e:
        job.status = JobStatus.failed
        job.error_log = f"Edit plan JSON parse error: {e}\nRaw: {raw[:500]}"
        job.save()
        return job

    # fallback: replace any asset name not in the manifest with a real one
    for i, scene in enumerate(plan):
        if scene.get("asset") not in asset_names:
            scene["asset"] = asset_names[i % len(asset_names)]

    edit_plan = {
        "job_id": job.job_id,
        "scenes": plan,
        "total_scenes": len(plan),
        "assets_used": len(set(s.get("asset") for s in plan)),
    }
    (out / "edit_plan.json").write_text(json.dumps(edit_plan, indent=2))

    # halt for human approval
    job.status = JobStatus.awaiting_approval
    job.current_step = 3
    job.save()

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 3, "label": "Edit Plan",
        "message": f"Edit plan ready — {len(plan)} scenes across {len(assets)} assets.",
        "ts": job.updated_at.isoformat(),
    })

    return job
