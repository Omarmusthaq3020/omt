"""VM Migration tool API.

All endpoints sit under /api/tools/vm-migration. The tool consumes the
global Azure session — it does not own its own login flow. Source and
target subscriptions are taken from the global session selection.
"""

from __future__ import annotations

import csv
import io
import json
import threading
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.auth.dependencies import (
    SessionHandle,
    get_authenticated_credential,
    get_session,
    require_selected_subscriptions,
)
from app.config import get_settings
from app.tools.vm_migration.service import MigrationManager

router = APIRouter(prefix="/api/tools/vm-migration", tags=["vm-migration"])


TOOL_KEY = "vm_migration"


class GenerateInventoryRequest(BaseModel):
    resource_group: Optional[str] = None


class StartMigrationRequest(BaseModel):
    threads: int = 4
    vms: List[dict]


class MarketplaceTermsRequest(BaseModel):
    vms: List[dict]


def _tool_state(handle: SessionHandle) -> Dict[str, Any]:
    state = handle.data.setdefault("tool_state", {}).setdefault(
        TOOL_KEY,
        {
            "manager": None,
            "inventory_state": _fresh_inventory_state(),
            "inventory_lock": threading.Lock(),
        },
    )
    return state


def _fresh_inventory_state() -> Dict[str, Any]:
    return {
        "job_id": None,
        "source_sub": None,
        "resource_group": None,
        "status": "idle",
        "rows": [],
        "headers": MigrationManager.inventory_headers(),
        "processed": 0,
        "total": 0,
        "error": None,
        "file_name": "GeneratedAzureVirtualMachines.csv",
    }


def _normalize_row(row: dict) -> dict:
    normalized = MigrationManager.normalize_row(row)
    return {header: normalized.get(header, "") for header in MigrationManager.inventory_headers()}


def _write_csv_bytes(rows: List[dict]) -> bytes:
    headers = MigrationManager.inventory_headers()
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=headers)
    writer.writeheader()
    for row in rows:
        writer.writerow({header: row.get(header, "") for header in headers})
    return buffer.getvalue().encode("utf-8-sig")


def _ensure_manager(state: Dict[str, Any], source_sub: str, target_sub: str, credential, threads: int = 1):
    manager = state.get("manager")
    if (
        not manager
        or manager.source_sub != source_sub
        or manager.target_sub != target_sub
    ):
        manager = MigrationManager(
            source_sub=source_sub,
            target_sub=target_sub,
            threads=threads,
            source_credential=credential,
            target_credential=credential,
        )
        manager.reset()
        state["manager"] = manager
    return manager


def _run_inventory_job(
    job_id: str,
    source_sub: str,
    resource_group: Optional[str],
    credential,
    inventory_state: Dict[str, Any],
    inventory_lock: threading.Lock,
) -> None:
    temp_manager = MigrationManager(
        source_sub=source_sub,
        target_sub=source_sub,
        threads=1,
        source_credential=credential,
        target_credential=credential,
    )

    def on_progress(row: dict, processed: int, total: int):
        with inventory_lock:
            if inventory_state["job_id"] != job_id:
                return
            inventory_state["rows"].append(row)
            inventory_state["processed"] = processed
            inventory_state["total"] = total

    try:
        rows = temp_manager.generate_inventory_from_source(
            progress_callback=on_progress,
            sort_rows=False,
            resource_group_filter=resource_group,
        )
        with inventory_lock:
            if inventory_state["job_id"] == job_id:
                inventory_state["rows"] = rows
                inventory_state["processed"] = len(rows)
                inventory_state["total"] = len(rows)
                inventory_state["status"] = "completed"
                inventory_state["error"] = None
    except Exception as exc:
        with inventory_lock:
            if inventory_state["job_id"] == job_id:
                inventory_state["status"] = "failed"
                inventory_state["error"] = str(exc)


def _marketplace_agreement_url(sub: str, publisher: str, product: str, plan: str) -> str:
    encoded = [urllib.parse.quote(value, safe="") for value in (publisher, product, plan)]
    return (
        f"https://management.azure.com/subscriptions/{sub}"
        f"/providers/Microsoft.MarketplaceOrdering/offerTypes/virtualmachine"
        f"/publishers/{encoded[0]}/offers/{encoded[1]}/plans/{encoded[2]}"
        "/agreements/current?api-version=2021-01-01"
    )


def _arm_request(credential, method: str, url: str, payload: Optional[dict] = None) -> dict:
    settings = get_settings()
    token = credential.get_token(settings.arm_scope).token
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8")
    return json.loads(text) if text else {}


def _marketplace_agreement_for_plan(credential, target_sub: str, plan: dict) -> dict:
    url = _marketplace_agreement_url(target_sub, plan["publisher"], plan["product"], plan["name"])
    agreement = _arm_request(credential, "GET", url)
    properties = agreement.get("properties", {})
    return {
        **plan,
        "accepted": bool(properties.get("accepted")),
        "license_text_link": properties.get("licenseTextLink"),
        "marketplace_terms_link": properties.get("marketplaceTermsLink"),
        "privacy_policy_link": properties.get("privacyPolicyLink"),
        "agreement": agreement,
    }


def _detect_marketplace_plans(
    vms: List[dict], source_sub: str, target_sub: str, credential
) -> List[dict]:
    manager = MigrationManager(
        source_sub=source_sub,
        target_sub=target_sub,
        threads=1,
        source_credential=credential,
        target_credential=credential,
    )
    plans: Dict[tuple, dict] = {}
    for raw_row in vms:
        row = _normalize_row(raw_row)
        vm_name = row.get("NAME")
        resource_group = row.get("RESOURCE_GROUP")
        if not vm_name or not resource_group:
            continue
        source_vm = manager.get_source_vm(resource_group, vm_name)
        plan = getattr(source_vm, "plan", None)
        if not plan:
            continue
        key = (plan.publisher, plan.product, plan.name)
        plans[key] = {
            "publisher": plan.publisher,
            "product": plan.product,
            "name": plan.name,
            "promotion_code": getattr(plan, "promotion_code", None),
            "vms": sorted(set(plans.get(key, {}).get("vms", []) + [vm_name])),
        }
    return list(plans.values())


@router.post("/inventory/generate")
def generate_inventory(
    payload: GenerateInventoryRequest,
    handle: SessionHandle = Depends(get_session),
    subs: Dict[str, str] = Depends(require_selected_subscriptions),
    credential=Depends(get_authenticated_credential),
) -> Dict[str, Any]:
    state = _tool_state(handle)
    inventory_state = state["inventory_state"]
    inventory_lock = state["inventory_lock"]

    job_id = str(uuid.uuid4())
    with inventory_lock:
        inventory_state.update({
            "job_id": job_id,
            "source_sub": subs["source_sub"],
            "resource_group": payload.resource_group,
            "status": "running",
            "rows": [],
            "headers": MigrationManager.inventory_headers(),
            "processed": 0,
            "total": 0,
            "error": None,
            "file_name": "GeneratedAzureVirtualMachines.csv",
        })

    worker = threading.Thread(
        target=_run_inventory_job,
        args=(
            job_id,
            subs["source_sub"],
            payload.resource_group,
            credential,
            inventory_state,
            inventory_lock,
        ),
        daemon=True,
    )
    worker.start()
    return {
        "status": "Inventory loading started",
        "job_id": job_id,
        "headers": MigrationManager.inventory_headers(),
        "file_name": "GeneratedAzureVirtualMachines.csv",
    }


@router.get("/inventory/resource-groups")
def list_inventory_resource_groups(
    subs: Dict[str, str] = Depends(require_selected_subscriptions),
    credential=Depends(get_authenticated_credential),
) -> Dict[str, List[str]]:
    temp_manager = MigrationManager(
        source_sub=subs["source_sub"],
        target_sub=subs["source_sub"],
        threads=1,
        source_credential=credential,
        target_credential=credential,
    )
    rg_names = set()
    for vm in temp_manager.source_compute_client.virtual_machines.list_all():
        rg = temp_manager.parse_resource_id(vm.id).get("resource_group")
        if rg:
            rg_names.add(rg)
    return {"resource_groups": sorted(rg_names)}


@router.get("/inventory/status")
def get_inventory_status(
    job_id: str,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    state = _tool_state(handle)
    inventory_state = state["inventory_state"]
    inventory_lock = state["inventory_lock"]
    with inventory_lock:
        if inventory_state["job_id"] != job_id:
            raise HTTPException(status_code=404, detail="Inventory job not found.")
        return {
            "job_id": inventory_state["job_id"],
            "status": inventory_state["status"],
            "processed": inventory_state["processed"],
            "total": inventory_state["total"],
            "rows": inventory_state["rows"],
            "headers": inventory_state["headers"],
            "file_name": inventory_state["file_name"],
            "vm_count": len(inventory_state["rows"]),
            "error": inventory_state["error"],
        }


@router.get("/inventory/download")
def download_inventory_csv(handle: SessionHandle = Depends(get_session)):
    state = _tool_state(handle)
    rows = state["inventory_state"].get("rows", [])
    if not rows:
        raise HTTPException(status_code=404, detail="No inventory data available to download.")
    content = _write_csv_bytes(rows)
    filename = state["inventory_state"].get("file_name", "GeneratedAzureVirtualMachines.csv")
    return StreamingResponse(
        io.BytesIO(content),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/inventory/upload")
async def upload_inventory(
    file: UploadFile = File(...),
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a CSV file.")
    try:
        content = await file.read()
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="CSV must be UTF-8 encoded.")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV header row is missing.")

    rows: List[dict] = []
    for raw in reader:
        normalized = _normalize_row(raw)
        if not any(str(value).strip() for value in normalized.values()):
            continue
        rows.append(normalized)

    if not rows:
        raise HTTPException(status_code=400, detail="Uploaded CSV has no VM rows.")

    state = _tool_state(handle)
    inventory_state = state["inventory_state"]
    inventory_lock = state["inventory_lock"]
    with inventory_lock:
        inventory_state.update({
            "job_id": None,
            "source_sub": None,
            "resource_group": None,
            "status": "completed",
            "rows": rows,
            "headers": MigrationManager.inventory_headers(),
            "processed": len(rows),
            "total": len(rows),
            "error": None,
            "file_name": file.filename,
        })

    return {
        "status": "Inventory uploaded",
        "rows": rows,
        "headers": MigrationManager.inventory_headers(),
        "file_name": file.filename,
        "vm_count": len(rows),
    }


@router.post("/marketplace/plans")
def marketplace_plans(
    payload: MarketplaceTermsRequest,
    subs: Dict[str, str] = Depends(require_selected_subscriptions),
    credential=Depends(get_authenticated_credential),
) -> Dict[str, List[dict]]:
    if not payload.vms:
        return {"plans": []}

    plans = []
    for plan in _detect_marketplace_plans(payload.vms, subs["source_sub"], subs["target_sub"], credential):
        try:
            current = _marketplace_agreement_for_plan(credential, subs["target_sub"], plan)
            current.pop("agreement", None)
            plans.append(current)
        except Exception as exc:
            plans.append({**plan, "accepted": False, "agreement_error": str(exc)})
    return {"plans": plans}


@router.post("/marketplace/accept")
def marketplace_accept(
    payload: MarketplaceTermsRequest,
    subs: Dict[str, str] = Depends(require_selected_subscriptions),
    credential=Depends(get_authenticated_credential),
) -> Dict[str, List[dict]]:
    if not payload.vms:
        return {"accepted": []}

    accepted = []
    for plan in _detect_marketplace_plans(payload.vms, subs["source_sub"], subs["target_sub"], credential):
        current = _marketplace_agreement_for_plan(credential, subs["target_sub"], plan)
        agreement = current.get("agreement") or {}
        properties = agreement.setdefault("properties", {})
        properties["accepted"] = True
        accepted_agreement = _arm_request(
            credential,
            "PUT",
            _marketplace_agreement_url(subs["target_sub"], plan["publisher"], plan["product"], plan["name"]),
            agreement,
        )
        accepted.append({
            **plan,
            "accepted": bool(accepted_agreement.get("properties", {}).get("accepted", True)),
        })
    return {"accepted": accepted}


@router.post("/start")
def start_migration(
    payload: StartMigrationRequest,
    background_tasks: BackgroundTasks,
    handle: SessionHandle = Depends(get_session),
    subs: Dict[str, str] = Depends(require_selected_subscriptions),
    credential=Depends(get_authenticated_credential),
) -> Dict[str, str]:
    if not payload.vms:
        raise HTTPException(status_code=400, detail="No VMs were provided.")

    state = _tool_state(handle)
    manager = _ensure_manager(state, subs["source_sub"], subs["target_sub"], credential, payload.threads)
    manager.threads = payload.threads

    if manager.is_running:
        raise HTTPException(status_code=409, detail="A migration is already running.")

    normalized_rows = [_normalize_row(row) for row in payload.vms]
    state["inventory_state"]["rows"] = normalized_rows
    background_tasks.add_task(manager.run_migration, normalized_rows)
    return {"status": "Migration started"}


@router.post("/cancel")
def cancel_all(handle: SessionHandle = Depends(get_session)) -> Dict[str, str]:
    manager = _tool_state(handle).get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    manager.cancel_all()
    return {"status": "Cancel all requested"}


@router.post("/cancel/{vm_name}")
def cancel_vm(vm_name: str, handle: SessionHandle = Depends(get_session)) -> Dict[str, str]:
    manager = _tool_state(handle).get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    manager.cancel_vm(vm_name)
    return {"status": f"Cancel requested for {vm_name}"}


@router.post("/snapshots/delete-target")
def delete_target_snapshots(handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    state = _tool_state(handle)
    manager = state.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    if manager.is_running:
        raise HTTPException(
            status_code=409,
            detail="Wait for migration to finish before deleting snapshots.",
        )

    rows = state["inventory_state"].get("rows", [])
    completed = [
        row for row in rows
        if manager.status.get(row.get("NAME"), {}).get("status") == "Completed"
    ]
    if not completed:
        raise HTTPException(
            status_code=400,
            detail="No completed migrated VMs found for target snapshot cleanup.",
        )

    result = manager.delete_target_snapshots_for_rows(completed, completed_only=True)
    return {"status": "Target snapshot cleanup finished", **result}


@router.post("/public-ip/move")
def move_public_ips_to_target(handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    state = _tool_state(handle)
    manager = state.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    if manager.is_running:
        raise HTTPException(
            status_code=409,
            detail="Wait for migration to finish before moving Public IPs.",
        )

    rows = state["inventory_state"].get("rows", [])
    completed = [
        row for row in rows
        if manager.status.get(row.get("NAME"), {}).get("status") == "Completed"
    ]
    if not completed:
        raise HTTPException(
            status_code=400,
            detail="No completed migrated VMs found for Public IP move.",
        )

    result = manager.move_public_ip_to_target_for_rows(completed, completed_only=True)
    return {"status": "Public IP move finished", **result}


@router.post("/public-ip/move/{vm_name}")
def move_public_ip_for_vm(vm_name: str, handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    state = _tool_state(handle)
    manager = state.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    if manager.is_running:
        raise HTTPException(
            status_code=409,
            detail="Wait for migration to finish before moving Public IPs.",
        )

    rows = state["inventory_state"].get("rows", [])
    if not any(row.get("NAME") == vm_name for row in rows):
        raise HTTPException(status_code=404, detail=f"VM {vm_name} was not found in the migration rows.")

    result = manager.move_public_ip_to_target_for_rows(rows, source_vm_filter=vm_name, completed_only=True)
    return {"status": f"Public IP move finished for {vm_name}", **result}


@router.get("/status")
def get_status(handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    manager = _tool_state(handle).get("manager")
    if not manager:
        return {"vms": {}, "logs": [], "is_running": False}
    return {"vms": manager.status, "logs": manager.logs[-100:], "is_running": manager.is_running}
