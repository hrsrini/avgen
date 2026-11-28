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

    import anthropic
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    prompt = f"""You are a video editor. Create a scene-by-scene edit plan mapping narration segments to visual assets.

NARRATION SCRIPT:
{script_text}

AVAILABLE ASSETS (in order):
{json.dumps(asset_names, indent=2)}

Create an edit plan as a JSON array. Each scene object must have:
- scene: integer (1-indexed)
- asset: filename string (from the assets list above)
- start_time: float seconds from start of narration
- duration: float seconds this asset is shown
- narration_segment: the script text spoken during this scene
- transition: "fade" or "cut"
- notes: brief note on what this scene shows

Distribute the script evenly across assets. Total duration should match the narration length.
Return ONLY valid JSON — no markdown fences, no explanation.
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
