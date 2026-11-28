from __future__ import annotations
import asyncio
import base64
import io
import json
import re
from pathlib import Path
from ..models import Job, JobStatus
from ..config import settings


def _encode_slide(path: Path, max_dim: int = 768) -> tuple[str, str]:
    from PIL import Image
    img = Image.open(path).convert("RGB")
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode(), "image/jpeg"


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

    asset_paths = [Path(a) for a in assets if Path(a).exists()]
    asset_names = [p.name for p in asset_paths]

    if not asset_names:
        job.status = JobStatus.failed
        job.error_log = "No image assets found. Add PNG/JPG slides to assets/ and re-upload the package."
        job.save()
        return job

    await ws_broadcast(job.job_id, {
        "type": "log", "step": 3, "label": "Edit Plan",
        "message": f"Building edit plan for {len(asset_names)} asset(s)…",
        "ts": job.updated_at.isoformat(),
    })

    # build vision content: narration + all slides
    asset_list_str = "\n".join(f"  {i+1}. {name}" for i, name in enumerate(asset_names))
    intro = (
        f"You are a video editor creating a scene-by-scene edit plan.\n\n"
        f"NARRATION SCRIPT:\n{script_text}\n\n"
        f"AVAILABLE SLIDES (use ONLY these exact filenames):\n{asset_list_str}\n\n"
        f"I am showing you each slide image so you can see its content and match it "
        f"to the most relevant narration segment."
    )
    content: list[dict] = [{"type": "text", "text": intro}]

    for i, slide_path in enumerate(asset_paths):
        try:
            b64, mime = _encode_slide(slide_path)
            content.append({
                "type": "image",
                "source": {"type": "base64", "media_type": mime, "data": b64},
            })
        except Exception:
            pass
        content.append({"type": "text", "text": f"[Slide {i + 1}: {slide_path.name}]"})

    instructions = f"""
Now create the edit plan. Rules:
- Divide the narration into {len(asset_names)} segments, one per slide
- Match each narration segment to the slide whose visual content best supports it
- The "asset" field MUST be exactly one of the filenames listed above — copy it character for character
- Do NOT invent placeholder names
- scene: integer (1-indexed)
- asset: exact filename from the list
- start_time: float seconds from start (cumulative)
- duration: float seconds for this scene (narration length / number of scenes)
- narration_segment: the portion of the script spoken during this scene
- transition: "fade" or "cut"
- notes: one sentence describing what this slide shows

Return ONLY a valid JSON array — no markdown fences, no explanation.
"""
    content.append({"type": "text", "text": instructions})

    import anthropic
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    def _generate():
        return client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=4096,
            messages=[{"role": "user", "content": content}],
        )

    message = await asyncio.to_thread(_generate)

    raw = message.content[0].text.strip()
    raw = re.sub(r"^```[a-z]*\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)

    try:
        plan = json.loads(raw)
    except json.JSONDecodeError as e:
        job.status = JobStatus.failed
        job.error_log = f"Edit plan JSON parse error: {e}\nRaw: {raw[:500]}"
        job.save()
        return job

    # safety fallback: replace any asset name not in the manifest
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
