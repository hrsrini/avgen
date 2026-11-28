from __future__ import annotations
from pathlib import Path
from ..models import Job, JobStatus
from ..config import settings


async def run(job: Job, ws_broadcast) -> Job:
    pkg = Path(job.package_path)
    out = Path(job.output_path)
    script_dest = out / "script.md"

    # if operator supplied a script, copy it and skip generation
    supplied = pkg / "script.md"
    if supplied.exists():
        script_dest.write_text(supplied.read_text(encoding="utf-8"))
        await ws_broadcast(job.job_id, {
            "type": "log", "step": 1, "label": "Script",
            "message": "Supplied script.md found — skipping generation.",
            "ts": job.updated_at.isoformat(),
        })
        job.current_step = 1
        job.has_script = True
        job.save()
        return job

    # generate via Claude Haiku
    if not settings.anthropic_api_key:
        job.status = JobStatus.failed
        job.error_log = "ANTHROPIC_API_KEY not set — cannot generate script."
        job.save()
        return job

    brief_text = (pkg / "brief.md").read_text(encoding="utf-8")
    brand_text = (pkg / "brand.md").read_text(encoding="utf-8") if (pkg / "brand.md").exists() else ""

    import anthropic
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    prompt = f"""You are a professional video scriptwriter. Write a narration script for a corporate explainer video.

BRIEF:
{brief_text}

BRAND:
{brand_text}

INSTRUCTIONS:
- Write spoken narration only — no stage directions, no [PAUSE], no scene labels
- Match the tone, audience, and length_target from the brief exactly
- Structure the script so it flows naturally when read aloud
- Output only the script text, nothing else
"""

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 1, "label": "Script",
        "message": "Generating narration script with Claude…",
        "ts": job.updated_at.isoformat(),
    })

    import asyncio
    message = await asyncio.to_thread(
        client.messages.create,
        model="claude-haiku-4-5-20251001",
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )

    script_text = message.content[0].text
    script_dest.write_text(script_text, encoding="utf-8")

    job.current_step = 1
    job.has_script = True
    job.save()

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 1, "label": "Script",
        "message": f"Script generated ({len(script_text.split())} words).",
        "ts": job.updated_at.isoformat(),
    })

    return job
