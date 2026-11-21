from __future__ import annotations
import traceback
from typing import Callable, Awaitable

from ..models import Job, JobStatus
from . import (
    stage01_ingest,
    stage02_script,
    stage03_voice,
    stage04_edit_plan,
    stage05_brand,
    stage06_render,
    stage07_review,
)

STAGES = [
    (0, "Ingest",     stage01_ingest.run),
    (1, "Script",     stage02_script.run),
    (2, "Voice",      stage03_voice.run),
    (3, "Edit Plan",  stage04_edit_plan.run),
    (4, "Brand",      stage05_brand.run),
    (5, "Render",     stage06_render.run),
    (6, "Review",     stage07_review.run),
]


async def run_pipeline(
    job: Job,
    ws_broadcast: Callable,
    jobs_registry: dict,
    resume_from: int = 0,
):
    for step, label, fn in STAGES:
        if step < resume_from:
            continue

        await ws_broadcast(job.job_id, {
            "type": "step_start",
            "step": step,
            "label": label,
            "message": f"Starting {label}…",
            "ts": job.updated_at.isoformat(),
        })

        try:
            job = await fn(job, ws_broadcast)
        except Exception as e:
            job.status = JobStatus.failed
            job.error_log = traceback.format_exc()
            job.save()
            jobs_registry[job.job_id] = job
            await ws_broadcast(job.job_id, {
                "type": "step_failed",
                "step": step,
                "label": label,
                "message": str(e),
                "ts": job.updated_at.isoformat(),
            })
            return

        jobs_registry[job.job_id] = job

        if job.status == JobStatus.failed:
            await ws_broadcast(job.job_id, {
                "type": "step_failed",
                "step": step,
                "label": label,
                "message": job.error_log or "Unknown error",
                "ts": job.updated_at.isoformat(),
            })
            return

        if job.status == JobStatus.awaiting_approval:
            await ws_broadcast(job.job_id, {
                "type": "awaiting_approval",
                "step": step,
                "label": label,
                "message": "Edit plan ready. Awaiting your approval.",
                "ts": job.updated_at.isoformat(),
            })
            return

        await ws_broadcast(job.job_id, {
            "type": "step_complete",
            "step": step,
            "label": label,
            "message": f"{label} complete.",
            "ts": job.updated_at.isoformat(),
        })

    job.status = JobStatus.complete
    job.save()
    jobs_registry[job.job_id] = job
    await ws_broadcast(job.job_id, {
        "type": "job_complete",
        "step": 6,
        "label": "Review",
        "message": "Pipeline complete. Outputs are ready.",
        "ts": job.updated_at.isoformat(),
    })
