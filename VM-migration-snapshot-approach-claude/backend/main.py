import csv
import io
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, List, Optional

import msal
from azure.core.credentials import AccessToken, TokenCredential
from azure.core.exceptions import ClientAuthenticationError
from fastapi import BackgroundTasks, Cookie, Depends, FastAPI, File, Header, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.migration import MigrationManager


AZURE_PUBLIC_CLIENT_ID = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
ARM_SCOPE = "https://management.azure.com/.default"
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
SESSION_TTL = 24 * 3600  # 24 hours

app = FastAPI(title="Azure VM Migration API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


class LoginStartRequest(BaseModel):
    tenant_id: Optional[str] = None


class MigrationConfig(BaseModel):
    source_sub: str
    target_sub: str
    threads: int = 4


class InventoryRequest(BaseModel):
    source_sub: str
    resource_group: Optional[str] = None


class StartMigrationRequest(BaseModel):
    source_sub: str
    target_sub: str
    threads: int = 4
    vms: List[dict]


class MarketplaceTermsRequest(BaseModel):
    source_sub: str
    target_sub: str
    vms: List[dict]


class SessionCredential(TokenCredential):
    def __init__(self, msal_app, account):
        self._msal_app = msal_app
        self._account = account

    def get_token(self, *scopes, **kwargs):
        effective_scopes = list(scopes) or [ARM_SCOPE]
        result = self._msal_app.acquire_token_silent(effective_scopes, account=self._account)
        if not result or "access_token" not in result:
            raise ClientAuthenticationError(message="The device-code session is no longer authenticated.")
        expires_on = int(result.get("expires_on") or (time.time() + int(result.get("expires_in", 3600))))
        return AccessToken(result["access_token"], expires_on)


def fetch_subscriptions(access_token: str):
    request = urllib.request.Request(
        "https://management.azure.com/subscriptions?api-version=2020-01-01",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return [
        {
            "id": item.get("subscriptionId"),
            "name": item.get("displayName"),
            "state": item.get("state"),
            "tenant_id": item.get("tenantId"),
        }
        for item in payload.get("value", [])
    ]


class AuthSession:
    def __init__(self):
        self.requested_tenant_id: Optional[str] = None
        self.tenant_id: Optional[str] = None
        self.authenticated_tenant_id: Optional[str] = None
        self.pending_login_id: Optional[str] = None
        self.pending_flow: Optional[dict] = None
        self.cache = msal.SerializableTokenCache()
        self.msal_app: Optional[msal.PublicClientApplication] = None
        self.account: Optional[dict] = None
        self.profile: Dict[str, object] = {
            "authenticated": False,
            "requested_tenant_id": None,
            "tenant_id": None,
            "authenticated_tenant_id": None,
            "tenant_filter_warning": None,
            "tenant_context_warning": None,
            "username": None,
            "subscriptions": [],
        }

    @staticmethod
    def _normalize_tenant_id(tenant_id: Optional[str]):
        if not tenant_id:
            return None
        cleaned = tenant_id.strip().strip("/").strip()
        if not cleaned:
            return None
        if cleaned.lower() in {"common", "organizations", "consumers"}:
            return cleaned.lower()
        if cleaned.startswith("https://login.microsoftonline.com/"):
            cleaned = cleaned.replace("https://login.microsoftonline.com/", "", 1).strip("/")
        return cleaned

    def _build_app(self, tenant_id: Optional[str]):
        authority = f"https://login.microsoftonline.com/{tenant_id or 'organizations'}"
        self.msal_app = msal.PublicClientApplication(
            AZURE_PUBLIC_CLIENT_ID,
            authority=authority,
            token_cache=self.cache,
        )

    def start_device_code(self, tenant_id: Optional[str]):
        self.requested_tenant_id = self._normalize_tenant_id(tenant_id)
        authority_tenant = self.requested_tenant_id or "organizations"
        try:
            self._build_app(authority_tenant)
            flow = self.msal_app.initiate_device_flow(scopes=[ARM_SCOPE])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if "user_code" not in flow:
            detail = flow.get("error_description") or flow.get("error") or "Failed to start Azure device-code flow."
            raise HTTPException(status_code=500, detail=detail)

        self.tenant_id = authority_tenant if authority_tenant != "organizations" else None
        self.pending_login_id = str(uuid.uuid4())
        self.pending_flow = flow
        self.profile.update(
            {
                "authenticated": False,
                "requested_tenant_id": self.requested_tenant_id,
                "tenant_id": self.tenant_id,
                "authenticated_tenant_id": None,
                "tenant_filter_warning": None,
                "tenant_context_warning": None,
                "username": None,
                "subscriptions": [],
            }
        )
        return {
            "login_id": self.pending_login_id,
            "user_code": flow["user_code"],
            "verification_uri": flow["verification_uri"],
            "expires_in": flow["expires_in"],
            "message": flow["message"],
        }

    def poll_device_code(self, login_id: str):
        if login_id != self.pending_login_id or not self.pending_flow or not self.msal_app:
            raise HTTPException(status_code=404, detail="Device-code flow not found or expired.")

        result = self.msal_app.acquire_token_by_device_flow(self.pending_flow)
        if "access_token" not in result:
            error = result.get("error")
            if error == "authorization_pending":
                return {"authenticated": False, "status": "pending"}
            if error == "slow_down":
                return {"authenticated": False, "status": "slow_down"}
            self.pending_login_id = None
            self.pending_flow = None
            raise HTTPException(
                status_code=400,
                detail=result.get("error_description", "Azure authentication failed."),
            )

        accounts = self.msal_app.get_accounts()
        if not accounts:
            raise HTTPException(status_code=500, detail="Azure login succeeded but no account was returned.")
        id_claims = result.get("id_token_claims", {}) or {}
        signed_in_tid = id_claims.get("tid")

        result_home_account_id = result.get("home_account_id")
        matched_account = None
        if result_home_account_id:
            for account in accounts:
                if account.get("home_account_id") == result_home_account_id:
                    matched_account = account
                    break
        self.account = matched_account or accounts[0]
        self.authenticated_tenant_id = signed_in_tid
        subscriptions = fetch_subscriptions(result["access_token"])
        self.profile["tenant_filter_warning"] = None
        self.profile["tenant_context_warning"] = None
        requested_tid = (self.requested_tenant_id or "").lower()
        if requested_tid and requested_tid not in {"organizations", "common", "consumers"}:
            if signed_in_tid and signed_in_tid.lower() != requested_tid:
                self.profile["tenant_context_warning"] = (
                    f"Signed-in tenant '{signed_in_tid}' differs from requested tenant "
                    f"'{self.requested_tenant_id}'. This is expected for some guest-user logins. "
                    "Continuing with subscription-based tenant filtering."
                )

            subscriptions_with_tenant = [sub for sub in subscriptions if sub.get("tenant_id")]
            if subscriptions_with_tenant:
                subscriptions = [
                    sub for sub in subscriptions
                    if (sub.get("tenant_id") or "").lower() == requested_tid
                ]
            else:
                # Some tenant configurations do not return tenant_id per subscription in this API response.
                # In that case keep the subscriptions from the authenticated session.
                self.profile["tenant_filter_warning"] = (
                    "Subscription tenant IDs were not returned by Azure. Showing accessible subscriptions "
                    "from the authenticated session."
                )

            if not subscriptions:
                self.pending_login_id = None
                self.pending_flow = None
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"No subscriptions were found in requested tenant '{self.requested_tenant_id}' "
                        f"for this account."
                    ),
                )

        username = (
            result.get("id_token_claims", {}).get("preferred_username")
            or self.account.get("username")
            or "Authenticated account"
        )
        self.profile.update(
            {
                "authenticated": True,
                "requested_tenant_id": self.requested_tenant_id,
                "tenant_id": self.tenant_id,
                "authenticated_tenant_id": self.authenticated_tenant_id,
                "tenant_filter_warning": self.profile.get("tenant_filter_warning"),
                "tenant_context_warning": self.profile.get("tenant_context_warning"),
                "username": username,
                "subscriptions": subscriptions,
            }
        )
        self.pending_login_id = None
        self.pending_flow = None
        return {"authenticated": True, "profile": self.profile}

    def get_credential(self):
        if not self.profile["authenticated"] or not self.msal_app or not self.account:
            raise HTTPException(status_code=400, detail="You are not authenticated.")
        return SessionCredential(self.msal_app, self.account)


def fresh_inventory_state() -> dict:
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


# Per-user session store: session_id -> {auth, manager, inventory_state, inventory_lock, created_at}
sessions: Dict[str, dict] = {}
sessions_lock = threading.Lock()

# Pending device-code flows before a session is created: login_id -> AuthSession
pending_flows: Dict[str, AuthSession] = {}
pending_flows_lock = threading.Lock()


def get_session(
    session_id: str = Header(None, alias="session-id"),
    cookie_session_id: str = Cookie(None, alias="azure_migration_session_id"),
) -> dict:
    session_id = session_id or cookie_session_id
    if not session_id:
        raise HTTPException(status_code=401, detail="Missing session. Please sign in.")
    with sessions_lock:
        session = sessions.get(session_id)
        if not session:
            raise HTTPException(status_code=401, detail="Invalid or expired session. Please sign in again.")
        if time.time() - session["created_at"] > SESSION_TTL:
            del sessions[session_id]
            raise HTTPException(status_code=401, detail="Session expired after 24 hours. Please sign in again.")
    return session


def ensure_subscription_available(session: dict, subscription_id: str):
    subscription_ids = {item["id"] for item in session["auth"].profile["subscriptions"]}
    if subscription_id not in subscription_ids:
        raise HTTPException(status_code=400, detail=f"Subscription {subscription_id} is not available in this login.")


def write_csv_bytes(rows: List[dict]) -> bytes:
    headers = MigrationManager.inventory_headers()
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=headers)
    writer.writeheader()
    for row in rows:
        writer.writerow({header: row.get(header, "") for header in headers})
    return output.getvalue().encode("utf-8-sig")


def normalize_inventory_row(row: dict):
    normalized = MigrationManager.normalize_row(row)
    return {header: normalized.get(header, "") for header in MigrationManager.inventory_headers()}


def marketplace_agreement_url(subscription_id: str, publisher: str, product: str, plan: str) -> str:
    encoded = [urllib.parse.quote(value, safe="") for value in (publisher, product, plan)]
    return (
        f"https://management.azure.com/subscriptions/{subscription_id}"
        f"/providers/Microsoft.MarketplaceOrdering/offerTypes/virtualmachine"
        f"/publishers/{encoded[0]}/offers/{encoded[1]}/plans/{encoded[2]}"
        "/agreements/current?api-version=2021-01-01"
    )


def arm_json_request(credential, method: str, url: str, payload: Optional[dict] = None) -> dict:
    token = credential.get_token(ARM_SCOPE).token
    data = None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8")
    return json.loads(text) if text else {}


def marketplace_agreement_for_plan(credential, target_sub: str, plan: dict) -> dict:
    url = marketplace_agreement_url(target_sub, plan["publisher"], plan["product"], plan["name"])
    agreement = arm_json_request(credential, "GET", url)
    properties = agreement.get("properties", {})
    return {
        **plan,
        "accepted": bool(properties.get("accepted")),
        "license_text_link": properties.get("licenseTextLink"),
        "marketplace_terms_link": properties.get("marketplaceTermsLink"),
        "privacy_policy_link": properties.get("privacyPolicyLink"),
        "agreement": agreement,
    }


def detect_marketplace_plans(payload: MarketplaceTermsRequest, credential) -> List[dict]:
    manager = MigrationManager(
        source_sub=payload.source_sub,
        target_sub=payload.target_sub,
        threads=1,
        source_credential=credential,
        target_credential=credential,
    )
    plans = {}
    for raw_row in payload.vms:
        row = normalize_inventory_row(raw_row)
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


def _run_inventory_job(
    job_id: str,
    source_sub: str,
    resource_group: Optional[str],
    credential,
    inventory_state: dict,
    inventory_lock: threading.Lock,
):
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


@app.get("/")
async def serve_frontend():
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend was not found.")
    return FileResponse(index_file)


@app.get("/auth/state")
async def auth_state(session: dict = Depends(get_session)):
    return session["auth"].profile


@app.post("/auth/device-code")
async def start_device_code_flow(payload: LoginStartRequest):
    auth = AuthSession()
    result = auth.start_device_code(payload.tenant_id)
    with pending_flows_lock:
        pending_flows[result["login_id"]] = auth
    return result


@app.get("/auth/device-code/poll")
async def poll_device_code(login_id: str, response: Response):
    with pending_flows_lock:
        auth = pending_flows.get(login_id)
    if not auth:
        raise HTTPException(status_code=404, detail="Device-code flow not found or expired.")

    result = auth.poll_device_code(login_id)

    if result.get("authenticated"):
        session_id = secrets.token_urlsafe(32)
        with sessions_lock:
            sessions[session_id] = {
                "auth": auth,
                "manager": None,
                "inventory_state": fresh_inventory_state(),
                "inventory_lock": threading.Lock(),
                "created_at": time.time(),
            }
        with pending_flows_lock:
            pending_flows.pop(login_id, None)
        result["session_id"] = session_id
        response.set_cookie(
            key="azure_migration_session_id",
            value=session_id,
            max_age=SESSION_TTL,
            httponly=False,
            samesite="lax",
        )

    return result


@app.post("/inventory/generate")
async def generate_inventory(payload: InventoryRequest, session: dict = Depends(get_session)):
    ensure_subscription_available(session, payload.source_sub)
    credential = session["auth"].get_credential()
    job_id = str(uuid.uuid4())
    inventory_state = session["inventory_state"]
    inventory_lock = session["inventory_lock"]

    with inventory_lock:
        inventory_state.update({
            "job_id": job_id,
            "source_sub": payload.source_sub,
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
        args=(job_id, payload.source_sub, payload.resource_group, credential, inventory_state, inventory_lock),
        daemon=True,
    )
    worker.start()
    return {
        "status": "Inventory loading started",
        "job_id": job_id,
        "headers": MigrationManager.inventory_headers(),
        "file_name": "GeneratedAzureVirtualMachines.csv",
    }


@app.get("/inventory/resource-groups")
async def list_inventory_resource_groups(source_sub: str, session: dict = Depends(get_session)):
    ensure_subscription_available(session, source_sub)

    credential = session["auth"].get_credential()
    temp_manager = MigrationManager(
        source_sub=source_sub,
        target_sub=source_sub,
        threads=1,
        source_credential=credential,
        target_credential=credential,
    )

    rg_names = set()
    for vm in temp_manager.source_compute_client.virtual_machines.list_all():
        vm_rg = temp_manager.parse_resource_id(vm.id).get("resource_group")
        if vm_rg:
            rg_names.add(vm_rg)
    return {"resource_groups": sorted(rg_names)}


@app.get("/inventory/status")
async def get_inventory_status(job_id: str, session: dict = Depends(get_session)):
    inventory_state = session["inventory_state"]
    inventory_lock = session["inventory_lock"]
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


@app.get("/inventory/download")
async def download_inventory_csv(session: dict = Depends(get_session)):
    rows = session["inventory_state"].get("rows", [])
    if not rows:
        raise HTTPException(status_code=404, detail="No inventory data available to download.")
    content = write_csv_bytes(rows)
    filename = session["inventory_state"].get("file_name", "GeneratedAzureVirtualMachines.csv")
    return StreamingResponse(
        io.BytesIO(content),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/setup")
async def setup_migration(config: MigrationConfig, session: dict = Depends(get_session)):
    ensure_subscription_available(session, config.source_sub)
    ensure_subscription_available(session, config.target_sub)

    credential = session["auth"].get_credential()
    manager = MigrationManager(
        source_sub=config.source_sub,
        target_sub=config.target_sub,
        threads=config.threads,
        source_credential=credential,
        target_credential=credential,
    )
    manager.reset()
    manager.log("Migration configuration saved.")
    session["manager"] = manager
    return {"status": "Configured"}


@app.post("/marketplace/plans")
async def list_marketplace_plans(payload: MarketplaceTermsRequest, session: dict = Depends(get_session)):
    ensure_subscription_available(session, payload.source_sub)
    ensure_subscription_available(session, payload.target_sub)
    if not payload.vms:
        return {"plans": []}

    credential = session["auth"].get_credential()
    plans = []
    for plan in detect_marketplace_plans(payload, credential):
        try:
            current = marketplace_agreement_for_plan(credential, payload.target_sub, plan)
            current.pop("agreement", None)
            plans.append(current)
        except Exception as exc:
            plans.append({**plan, "accepted": False, "agreement_error": str(exc)})

    return {"plans": plans}


@app.post("/marketplace/accept")
async def accept_marketplace_terms(payload: MarketplaceTermsRequest, session: dict = Depends(get_session)):
    ensure_subscription_available(session, payload.source_sub)
    ensure_subscription_available(session, payload.target_sub)
    if not payload.vms:
        return {"accepted": []}

    credential = session["auth"].get_credential()
    accepted = []
    for plan in detect_marketplace_plans(payload, credential):
        current = marketplace_agreement_for_plan(credential, payload.target_sub, plan)
        agreement = current.get("agreement") or {}
        properties = agreement.setdefault("properties", {})
        properties["accepted"] = True
        accepted_agreement = arm_json_request(
            credential,
            "PUT",
            marketplace_agreement_url(payload.target_sub, plan["publisher"], plan["product"], plan["name"]),
            agreement,
        )
        accepted.append({
            **plan,
            "accepted": bool(accepted_agreement.get("properties", {}).get("accepted", True)),
        })

    return {"accepted": accepted}


@app.post("/start")
async def start_migration(
    payload: StartMigrationRequest,
    background_tasks: BackgroundTasks,
    session: dict = Depends(get_session),
):
    ensure_subscription_available(session, payload.source_sub)
    ensure_subscription_available(session, payload.target_sub)

    if not payload.vms:
        raise HTTPException(status_code=400, detail="No VMs were provided.")

    manager = session.get("manager")
    if not manager or manager.source_sub != payload.source_sub or manager.target_sub != payload.target_sub:
        credential = session["auth"].get_credential()
        manager = MigrationManager(
            source_sub=payload.source_sub,
            target_sub=payload.target_sub,
            threads=payload.threads,
            source_credential=credential,
            target_credential=credential,
        )
        manager.reset()
        session["manager"] = manager

    if manager.is_running:
        raise HTTPException(status_code=409, detail="A migration is already running.")

    normalized_rows = [normalize_inventory_row(row) for row in payload.vms]
    session["inventory_state"]["rows"] = normalized_rows
    background_tasks.add_task(manager.run_migration, normalized_rows)
    return {"status": "Migration started"}


@app.post("/cancel")
async def cancel_all_migrations(session: dict = Depends(get_session)):
    manager = session.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    manager.cancel_all()
    return {"status": "Cancel all requested"}


@app.post("/cancel/{vm_name}")
async def cancel_vm_migration(vm_name: str, session: dict = Depends(get_session)):
    manager = session.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    manager.cancel_vm(vm_name)
    return {"status": f"Cancel requested for {vm_name}"}


@app.post("/snapshots/delete-target")
async def delete_target_snapshots(session: dict = Depends(get_session)):
    manager = session.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    if manager.is_running:
        raise HTTPException(status_code=409, detail="Wait for migration to finish before deleting snapshots.")

    rows = session["inventory_state"].get("rows", [])
    completed = [
        row for row in rows
        if manager.status.get(row.get("NAME"), {}).get("status") == "Completed"
    ]
    if not completed:
        raise HTTPException(status_code=400, detail="No completed migrated VMs found for target snapshot cleanup.")

    result = manager.delete_target_snapshots_for_rows(completed, completed_only=True)
    return {
        "status": "Target snapshot cleanup finished",
        **result,
    }


@app.post("/public-ip/move")
def move_public_ips_to_target(session: dict = Depends(get_session)):
    manager = session.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    if manager.is_running:
        raise HTTPException(status_code=409, detail="Wait for migration to finish before moving Public IPs.")

    rows = session["inventory_state"].get("rows", [])
    completed = [
        row for row in rows
        if manager.status.get(row.get("NAME"), {}).get("status") == "Completed"
    ]
    if not completed:
        raise HTTPException(status_code=400, detail="No completed migrated VMs found for Public IP move.")

    result = manager.move_public_ip_to_target_for_rows(completed, completed_only=True)
    return {
        "status": "Public IP move finished",
        **result,
    }


@app.post("/public-ip/move/{vm_name}")
def move_public_ip_to_target(vm_name: str, session: dict = Depends(get_session)):
    manager = session.get("manager")
    if not manager:
        raise HTTPException(status_code=400, detail="No migration is configured.")
    if manager.is_running:
        raise HTTPException(status_code=409, detail="Wait for migration to finish before moving Public IPs.")

    rows = session["inventory_state"].get("rows", [])
    if not any(row.get("NAME") == vm_name for row in rows):
        raise HTTPException(status_code=404, detail=f"VM {vm_name} was not found in the migration rows.")

    result = manager.move_public_ip_to_target_for_rows(rows, source_vm_filter=vm_name, completed_only=True)
    return {
        "status": f"Public IP move finished for {vm_name}",
        **result,
    }


@app.post("/inventory/upload")
async def upload_inventory(file: UploadFile = File(...), session: dict = Depends(get_session)):
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a CSV file.")

    try:
        content = await file.read()
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="CSV must be UTF-8 encoded.")

    stream = io.StringIO(text)
    reader = csv.DictReader(stream)
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV header row is missing.")

    rows = []
    for raw_row in reader:
        normalized_row = normalize_inventory_row(raw_row)
        if not any(str(value).strip() for value in normalized_row.values()):
            continue
        rows.append(normalized_row)

    if not rows:
        raise HTTPException(status_code=400, detail="Uploaded CSV has no VM rows.")

    inventory_state = session["inventory_state"]
    inventory_lock = session["inventory_lock"]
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


@app.get("/status")
async def get_status(session: dict = Depends(get_session)):
    manager = session.get("manager")
    if not manager:
        return {"vms": {}, "logs": [], "is_running": False}
    return {"vms": manager.status, "logs": manager.logs[-100:], "is_running": manager.is_running}
