from __future__ import annotations
import asyncio
import base64
import io
import json
from pathlib import Path
from ..models import Job, JobStatus
from ..config import settings


def _encode_slide(path: Path, max_dim: int = 1024) -> tuple[str, str]:
    from PIL import Image
    img = Image.open(path).convert("RGB")
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode(), "image/jpeg"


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

    if not settings.anthropic_api_key:
        job.status = JobStatus.failed
        job.error_log = "ANTHROPIC_API_KEY not set — cannot generate script."
        job.save()
        return job

    brief_text = (pkg / "brief.md").read_text(encoding="utf-8")
    brand_text = (pkg / "brand.md").read_text(encoding="utf-8") if (pkg / "brand.md").exists() else ""

    # load slide paths from manifest written by stage01
    manifest_path = out / "asset_manifest.json"
    slide_paths: list[Path] = []
    if manifest_path.exists():
        raw = json.loads(manifest_path.read_text())
        slide_paths = [Path(p) for p in raw if Path(p).exists()]
    if not slide_paths:
        assets_dir = pkg / "assets"
        slide_paths = sorted(
            p for p in assets_dir.iterdir()
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
        )

    # build multi-modal content: brief + each slide image
    intro = (
        f"You are a professional video scriptwriter creating narration for a corporate explainer video.\n\n"
        f"BRIEF:\n{brief_text}\n\n"
        f"BRAND TONE:\n{brand_text}\n\n"
        f"Below are {len(slide_paths)} presentation slides in sequence. "
        f"Write narration that speaks directly to what is visible in each slide, in order. "
        f"Cover each slide in roughly equal time. "
        f"Match the tone, audience, and length_target from the brief. "
        f"Output ONLY the spoken narration — no slide labels, no stage directions, no markdown."
    )
    content: list[dict] = [{"type": "text", "text": intro}]

    for i, slide_path in enumerate(slide_paths):
        try:
            b64, mime = _encode_slide(slide_path)
            content.append({
                "type": "image",
                "source": {"type": "base64", "media_type": mime, "data": b64},
            })
        except Exception:
            pass
        content.append({"type": "text", "text": f"[Slide {i + 1} of {len(slide_paths)}: {slide_path.name}]"})

    content.append({"type": "text", "text": "Write the narration script now, covering all slides in order:"})

    import anthropic
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 1, "label": "Script",
        "message": f"Analyzing {len(slide_paths)} slides and generating narration…",
        "ts": job.updated_at.isoformat(),
    })

    def _generate():
        return client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=4096,
            messages=[{"role": "user", "content": content}],
        )

    message = await asyncio.to_thread(_generate)
    script_text = message.content[0].text.strip()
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
