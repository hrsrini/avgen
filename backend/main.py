from __future__ import annotations
import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import zipfile
import io
from fastapi import FastAPI, BackgroundTasks, WebSocket, WebSocketDisconnect, HTTPException, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .models import Job, JobStatus, OutputFile
from .pipeline.runner import run_pipeline

app = FastAPI(title="AVGen")

# ── in-memory state ──────────────────────────────────────────────────────────
jobs: dict[str, Job] = {}
ws_connections: dict[str, list[WebSocket]] = {}


# ── startup — rebuild state from job.json files ───────────────────────────────
@app.on_event("startup")
async def load_jobs():
    outputs = settings.outputs_dir
    if not outputs.exists():
        return
    for job_dir in outputs.iterdir():
        if job_dir.is_dir() and (job_dir / "job.json").exists():
            try:
                job = Job.load(job_dir.name, outputs)
                jobs[job.job_id] = job
            except Exception:
                pass


# ── WebSocket broadcast ───────────────────────────────────────────────────────
async def ws_broadcast(job_id: str, event: dict):
    conns = ws_connections.get(job_id, [])
    dead = []
    for ws in conns:
        try:
            await ws.send_text(json.dumps(event))
        except Exception:
            dead.append(ws)
    for d in dead:
        conns.remove(d)


@app.websocket("/ws/{job_id}")
async def websocket_endpoint(websocket: WebSocket, job_id: str):
    await websocket.accept()
    ws_connections.setdefault(job_id, []).append(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_connections.get(job_id, []).remove(websocket)


# ── helpers ───────────────────────────────────────────────────────────────────
def _parse_brief(package_path: Path) -> dict:
    brief_file = package_path / "brief.md"
    if not brief_file.exists():
        raise FileNotFoundError(f"brief.md not found in {package_path}")
    text = brief_file.read_text(encoding="utf-8")
    result = {}
    for line in text.splitlines():
        stripped = line.strip()
        # skip blank lines, comments, YAML block indicators, list items, indented continuation
        if not stripped or stripped.startswith("#") or stripped.startswith("-") or line.startswith(" "):
            continue
        m = re.match(r"^([\w_]+):\s*(.+)$", stripped)
        if m:
            val = m.group(2).split("#")[0].strip().strip('"\'')
            # skip YAML block scalar markers
            if val in ("|", ">", "|-", ">-"):
                continue
            result[m.group(1)] = val
    return result


def _scan_outputs(job: Job) -> list[OutputFile]:
    out_dir = Path(job.output_path)
    files = []
    for ratio, name in [("16:9", "final-16x9.mp4"), ("9:16", "final-9x16.mp4")]:
        p = out_dir / name
        if p.exists():
            files.append(OutputFile(
                filename=name,
                ratio=ratio,
                ready=True,
                size_mb=round(p.stat().st_size / 1_048_576, 2),
            ))
    return files


# ── REST endpoints ────────────────────────────────────────────────────────────
@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": [j.model_dump(mode="json") for j in jobs.values()]}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "Job not found")
    return jobs[job_id].model_dump(mode="json")


@app.post("/api/jobs/{job_id}/start")
async def start_job(job_id: str, background_tasks: BackgroundTasks):
    package_path = settings.packages_dir / job_id
    if not package_path.exists():
        raise HTTPException(404, f"Package folder '{job_id}' not found in /packages")

    try:
        brief = _parse_brief(package_path)
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))

    output_path = settings.outputs_dir / job_id
    formats_raw = brief.get("output_formats", "[16:9]")
    # strip brackets, quotes, and trailing labels like " MP4"
    formats = [
        re.sub(r"[^0-9:]", "", f.strip().strip("[]'\""))
        for f in formats_raw.split(",")
        if re.search(r"\d+:\d+", f)
    ]
    if not formats:
        formats = ["16:9"]

    job = Job(
        job_id=job_id,
        client=brief.get("client", job_id),
        title=brief.get("title", job_id),
        status=JobStatus.in_progress,
        current_step=0,
        package_path=str(package_path),
        output_path=str(output_path),
        formats=formats,
        has_script=(package_path / "script.md").exists(),
        brand_spec=str(package_path / "brand.md"),
    )
    jobs[job_id] = job
    job.save()

    background_tasks.add_task(run_pipeline, job, ws_broadcast, jobs)
    return job.model_dump(mode="json")


@app.post("/api/jobs/{job_id}/approve")
async def approve_job(job_id: str, background_tasks: BackgroundTasks):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job.status != JobStatus.awaiting_approval:
        raise HTTPException(400, f"Job is not awaiting approval (status: {job.status})")
    job.status = JobStatus.in_progress
    job.save()
    background_tasks.add_task(run_pipeline, job, ws_broadcast, jobs, resume_from=4)
    return job.model_dump(mode="json")


@app.post("/api/jobs/{job_id}/reject")
async def reject_job(job_id: str, background_tasks: BackgroundTasks):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job.status != JobStatus.awaiting_approval:
        raise HTTPException(400, "Job is not awaiting approval")
    job.status = JobStatus.in_progress
    job.current_step = 1
    job.save()
    background_tasks.add_task(run_pipeline, job, ws_broadcast, jobs, resume_from=1)
    return job.model_dump(mode="json")


@app.post("/api/jobs/{job_id}/resume")
async def resume_job(job_id: str, background_tasks: BackgroundTasks):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    if job.status not in (JobStatus.failed,):
        raise HTTPException(400, "Only failed jobs can be resumed")
    job.status = JobStatus.in_progress
    job.error_log = None
    job.save()
    background_tasks.add_task(run_pipeline, job, ws_broadcast, jobs, resume_from=job.current_step)
    return job.model_dump(mode="json")


@app.get("/api/jobs/{job_id}/outputs")
async def get_outputs(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {"outputs": _scan_outputs(job)}


@app.get("/api/jobs/{job_id}/download/{filename}")
async def download_file(job_id: str, filename: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    file_path = Path(job.output_path) / filename
    if not file_path.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(str(file_path), filename=filename)


@app.get("/api/jobs/{job_id}/edit-plan")
async def get_edit_plan(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    plan_path = Path(job.output_path) / "edit_plan.json"
    if not plan_path.exists():
        raise HTTPException(404, "Edit plan not yet generated")
    return json.loads(plan_path.read_text())


@app.get("/packages")
async def list_packages():
    pkg_dir = settings.packages_dir
    if not pkg_dir.exists():
        return {"packages": []}
    packages = []
    for p in sorted(pkg_dir.iterdir()):
        if p.is_dir() and (p / "brief.md").exists():
            try:
                brief = _parse_brief(p)
                packages.append({
                    "folder": p.name,
                    "client": brief.get("client", p.name),
                    "title": brief.get("title", p.name),
                    "job_id": brief.get("job_id", p.name),
                })
            except Exception:
                pass
    return {"packages": packages}


# ── package upload ────────────────────────────────────────────────────────────
@app.post("/api/upload-package")
async def upload_package(file: UploadFile = File(...)):
    if not file.filename.endswith(".zip"):
        raise HTTPException(400, "Only .zip files are accepted")

    data = await file.read()
    if len(data) > 500 * 1024 * 1024:
        raise HTTPException(400, "Package zip must be under 500 MB")

    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise HTTPException(400, "File is not a valid zip archive")

    names = zf.namelist()

    # detect top-level folder — ignore macOS metadata dirs
    _ignore_prefixes = {"__MACOSX", ".DS_Store", "__pycache__"}
    real_tops = {
        n.split("/")[0] for n in names
        if n.strip() and n.split("/")[0] not in _ignore_prefixes
    }
    if len(real_tops) == 1:
        folder_name = real_tops.pop()
        prefix = folder_name + "/"
    else:
        folder_name = Path(file.filename).stem
        prefix = ""

    # validate required files exist inside zip
    def _has(rel: str) -> bool:
        return any(n == prefix + rel or n.endswith("/" + rel) for n in names)

    if not _has("brief.md"):
        raise HTTPException(400, "Zip must contain brief.md")
    if not _has("brand.md"):
        raise HTTPException(400, "Zip must contain brand.md")

    dest = settings.packages_dir / folder_name
    dest.mkdir(parents=True, exist_ok=True)

    for member in zf.infolist():
        if member.is_dir():
            continue
        # skip macOS metadata
        if any(part in _ignore_prefixes for part in member.filename.split("/")):
            continue
        rel_path = member.filename
        if prefix and rel_path.startswith(prefix):
            rel_path = rel_path[len(prefix):]
        if not rel_path:
            continue
        out_file = dest / rel_path
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(zf.read(member.filename))

    # always ensure assets/ exists so ingest doesn't fail on empty packages
    (dest / "assets").mkdir(exist_ok=True)

    # read brief to return metadata
    try:
        brief = _parse_brief(dest)
    except Exception:
        brief = {}

    return {
        "folder": folder_name,
        "client": brief.get("client", folder_name),
        "title": brief.get("title", folder_name),
        "job_id": brief.get("job_id", folder_name),
    }


# ── static frontend ───────────────────────────────────────────────────────────
frontend_dir = Path(__file__).parent.parent / "frontend"
app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
