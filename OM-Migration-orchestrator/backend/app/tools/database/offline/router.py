"""HTTP endpoints for the offline database migration tool."""

from __future__ import annotations

import threading
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth.dependencies import SessionHandle, get_session
from app.tools.database.offline import dialects, runner

router = APIRouter(prefix="/api/tools/database/offline", tags=["database-offline"])


class EndpointModel(BaseModel):
    ssh_host: str
    ssh_port: int = 22
    ssh_user: str
    ssh_password: Optional[str] = None
    ssh_private_key: Optional[str] = None
    db_host: str
    db_port: int
    db_user: str
    db_password: str
    db_name: str
    extras: Optional[Dict[str, Any]] = None
    connection_mode: str = "native"
    container_name: Optional[str] = None


class StartMigrationRequest(BaseModel):
    dialect: str
    source: EndpointModel
    target: EndpointModel


class TestConnectionRequest(BaseModel):
    dialect: str
    endpoint: EndpointModel


@router.post("/test-connection")
def test_connection(
    payload: TestConnectionRequest,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    try:
        dialect = dialects.get_dialect(payload.dialect)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"Unknown dialect '{payload.dialect}'.")
    if not dialect["supported"]:
        raise HTTPException(
            status_code=400,
            detail=f"Dialect '{payload.dialect}' has no connection-test implementation yet.",
        )
    if not (payload.endpoint.ssh_password or payload.endpoint.ssh_private_key):
        raise HTTPException(status_code=400, detail="Endpoint needs an SSH password or private key.")

    try:
        endpoint = runner.EndpointConfig(**payload.endpoint.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return runner.test_endpoint(payload.dialect, endpoint)


@router.get("/dialects")
def list_dialects() -> Dict[str, Any]:
    return {"dialects": dialects.list_dialects()}


@router.get("/dialects/{key}")
def dialect_detail(key: str) -> Dict[str, Any]:
    try:
        d = dialects.get_dialect(key)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown dialect '{key}'.")
    return {
        "key": key,
        "label": d["label"],
        "default_port": d["default_port"],
        "supported": d["supported"],
        "docker_supported": d.get("docker_supported", False),
        "explanation": d["explanation"],
        "tooling_notes": d["tooling_notes"],
        "prereqs": d["prereqs"],
        "dump_command_template": d["dump_cmd"],
        "restore_command_template": d["restore_cmd"],
        "dump_command_template_docker": d.get("dump_cmd_docker", ""),
        "restore_command_template_docker": d.get("restore_cmd_docker", ""),
        "required_fields": dialects.required_fields(key),
    }


@router.post("/migrations")
def start_migration(
    payload: StartMigrationRequest,
    background_tasks: BackgroundTasks,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    try:
        dialect = dialects.get_dialect(payload.dialect)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"Unknown dialect '{payload.dialect}'.")
    if not dialect["supported"]:
        raise HTTPException(
            status_code=400,
            detail=f"Dialect '{payload.dialect}' is in the dropdown but the dump+restore flow is not yet implemented.",
        )

    if not (payload.source.ssh_password or payload.source.ssh_private_key):
        raise HTTPException(status_code=400, detail="Source needs an SSH password or private key.")
    if not (payload.target.ssh_password or payload.target.ssh_private_key):
        raise HTTPException(status_code=400, detail="Target needs an SSH password or private key.")

    job_id = uuid.uuid4().hex
    try:
        source_cfg = runner.EndpointConfig(**payload.source.model_dump())
        target_cfg = runner.EndpointConfig(**payload.target.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job = runner.MigrationJob(
        job_id=job_id,
        dialect_key=payload.dialect,
        source=source_cfg,
        target=target_cfg,
    )
    runner.register_job(job)

    def _start():
        threading.Thread(target=runner.run_offline_migration, args=(job,), daemon=True).start()

    background_tasks.add_task(_start)
    return {"job_id": job_id, "status": "accepted"}


@router.get("/migrations/{job_id}")
def get_migration_status(
    job_id: str,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    job = runner.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Migration job not found.")
    return job.public_dict()


@router.get("/migrations")
def list_migrations(
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, List[Dict[str, Any]]]:
    return {"migrations": [j.public_dict() for j in runner.all_jobs()]}
