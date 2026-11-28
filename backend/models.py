from __future__ import annotations
from datetime import datetime
from enum import Enum
from pathlib import Path
from pydantic import BaseModel


class JobStatus(str, Enum):
    pending = "pending"
    in_progress = "in_progress"
    awaiting_approval = "awaiting_approval"
    complete = "complete"
    failed = "failed"


class OutputFile(BaseModel):
    filename: str
    ratio: str = ""
    ready: bool = True
    size_mb: float | None = None


class Job(BaseModel):
    job_id: str
    client: str
    title: str
    status: JobStatus = JobStatus.pending
    current_step: int = 0
    created_at: datetime = None
    updated_at: datetime = None
    package_path: str = ""
    output_path: str = ""
    formats: list[str] = ["16:9"]
    has_script: bool = False
    brand_spec: str = ""
    error_log: str | None = None
    outputs: list[OutputFile] = []

    def model_post_init(self, __context):
        now = datetime.utcnow()
        if self.created_at is None:
            self.created_at = now
        if self.updated_at is None:
            self.updated_at = now

    def touch(self) -> None:
        self.updated_at = datetime.utcnow()

    def save(self) -> None:
        self.touch()
        import json
        out = Path(self.output_path)
        out.mkdir(parents=True, exist_ok=True)
        (out / "job.json").write_text(self.model_dump_json(indent=2))

    @classmethod
    def load(cls, job_id: str, outputs_dir: Path) -> "Job":
        data = (outputs_dir / job_id / "job.json").read_text()
        import json
        return cls.model_validate_json(data)
