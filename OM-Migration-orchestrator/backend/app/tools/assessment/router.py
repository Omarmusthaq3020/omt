"""Assessment tool API.

All endpoints sit under /api/tools/assessment. The Azure assessment path
consumes the global Azure session (no Azure login endpoints here). AWS
credentials and GCP OAuth remain inside the tool because they are
non-Azure source-cloud credentials.
"""

from __future__ import annotations

import base64
import hashlib
import json as json_lib
import logging
import os
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import boto3
import openai
import pandas as pd
import requests
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.auth.dependencies import (
    SessionHandle,
    get_authenticated_credential,
    get_session,
)
from app.config import get_settings
from app.tools.assessment.service import (
    architecture_generator,
    aws_assessment as aws_assessment_module,
    script as assessment_script,
)
from app.tools.assessment.service.config import (
    AIAnalysisConfig,
    AzureOpenAIConfig,
    ExcelExportConfig,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tools/assessment", tags=["assessment"])

TOOL_KEY = "assessment"


def _tool_state(handle: SessionHandle) -> Dict[str, Any]:
    return handle.data.setdefault("tool_state", {}).setdefault(
        TOOL_KEY,
        {
            "assessment_jobs": {},
            "chat_sessions": {},
            "gcp_oauth_sessions": {},
        },
    )


# ---------------------------------------------------------------------------
# AWS credentials
# ---------------------------------------------------------------------------

class AwsCredentials(BaseModel):
    aws_access_key_id: str
    aws_secret_access_key: str
    aws_session_token: Optional[str] = None
    region_name: str


@router.post("/auth/aws/validate")
def aws_validate(creds: AwsCredentials) -> Dict[str, Any]:
    try:
        session = boto3.Session(
            aws_access_key_id=creds.aws_access_key_id,
            aws_secret_access_key=creds.aws_secret_access_key,
            aws_session_token=creds.aws_session_token,
            region_name=creds.region_name,
        )
        sts = session.client("sts")
        identity = sts.get_caller_identity()
        return {
            "status": "valid",
            "account_id": identity["Account"],
            "arn": identity["Arn"],
            "user_id": identity["UserId"],
        }
    except Exception as exc:
        log.exception("AWS auth validate failed")
        raise HTTPException(status_code=401, detail=f"AWS authentication failed: {exc}") from exc


@router.post("/auth/aws/discover-regions")
def aws_discover_regions(creds: AwsCredentials) -> List[Dict[str, Any]]:
    def _get_all_regions(region: str) -> List[str]:
        session = boto3.Session(
            aws_access_key_id=creds.aws_access_key_id,
            aws_secret_access_key=creds.aws_secret_access_key,
            aws_session_token=creds.aws_session_token,
            region_name=region,
        )
        ec2 = session.client("ec2")
        resp = ec2.describe_regions()
        return [r["RegionName"] for r in resp["Regions"]]

    base_region = creds.region_name or "us-east-1"
    try:
        all_regions = _get_all_regions(base_region)
    except Exception:
        if base_region != "us-east-1":
            all_regions = _get_all_regions("us-east-1")
        else:
            raise

    def _check_region(region_name: str):
        try:
            session = boto3.Session(
                aws_access_key_id=creds.aws_access_key_id,
                aws_secret_access_key=creds.aws_secret_access_key,
                aws_session_token=creds.aws_session_token,
                region_name=region_name,
            )
            try:
                tagging = session.client("resourcegroupstaggingapi")
                resp = tagging.get_resources(ResourcesPerPage=1)
                if resp.get("ResourceTagMappingList"):
                    return {"id": region_name, "has_resources": True}
            except Exception:
                pass
            try:
                ec2 = session.client("ec2")
                if ec2.describe_instances(MaxResults=5).get("Reservations"):
                    return {"id": region_name, "has_resources": True}
                vpcs = ec2.describe_vpcs(MaxResults=5).get("Vpcs", [])
                if len(vpcs) > 1 or (vpcs and not vpcs[0].get("IsDefault", True)):
                    return {"id": region_name, "has_resources": True}
            except Exception:
                pass
        except Exception:
            pass
        return None

    active: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(25, len(all_regions))) as pool:
        for result in pool.map(_check_region, all_regions):
            if result:
                active.append(result)
    active.sort(key=lambda r: r["id"])
    return active


# ---------------------------------------------------------------------------
# GCP OAuth (PKCE)
# ---------------------------------------------------------------------------

class GcpOAuthStartRequest(BaseModel):
    project_id: Optional[str] = None


class GcpOAuthExchangeRequest(BaseModel):
    session_id: str
    state: str
    code: str


def _urlsafe_b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("utf-8").rstrip("=")


def _cleanup_expired_gcp(sessions: Dict[str, dict]) -> None:
    now = datetime.now(timezone.utc)
    expired = [sid for sid, s in sessions.items() if s.get("expires_at") and s["expires_at"] < now]
    for sid in expired:
        sessions.pop(sid, None)


@router.post("/auth/gcp/oauth-start")
def gcp_oauth_start(
    payload: GcpOAuthStartRequest,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    settings = get_settings()
    sessions = _tool_state(handle)["gcp_oauth_sessions"]
    _cleanup_expired_gcp(sessions)

    if not settings.gcp_oauth_client_id or settings.gcp_oauth_client_id.startswith("REPLACE_"):
        raise HTTPException(
            status_code=500,
            detail="GCP OAuth client ID is not configured. Set gcp_oauth_client_id in config.",
        )
    if not settings.gcp_oauth_redirect_uri:
        raise HTTPException(status_code=500, detail="GCP OAuth redirect URI is not configured.")

    session_id = str(uuid.uuid4())
    state = session_id
    verifier = _urlsafe_b64encode(os.urandom(48))
    challenge = _urlsafe_b64encode(hashlib.sha256(verifier.encode("utf-8")).digest())

    scope = " ".join([
        "openid",
        "email",
        "profile",
        "https://www.googleapis.com/auth/cloud-platform.read-only",
    ])
    params = {
        "client_id": settings.gcp_oauth_client_id,
        "redirect_uri": settings.gcp_oauth_redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + "&".join(
        f"{k}={requests.utils.quote(str(v), safe='')}" for k, v in params.items()
    )

    sessions[session_id] = {
        "session_id": session_id,
        "status": "pending",
        "project_id": (payload.project_id or "").strip(),
        "state": state,
        "code_verifier": verifier,
        "created_at": datetime.now(timezone.utc),
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=15),
    }
    return {
        "session_id": session_id,
        "auth_url": auth_url,
        "project_id": sessions[session_id]["project_id"],
        "expires_in_seconds": 900,
    }


@router.post("/auth/gcp/oauth-exchange")
def gcp_oauth_exchange(
    payload: GcpOAuthExchangeRequest,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    settings = get_settings()
    sessions = _tool_state(handle)["gcp_oauth_sessions"]
    session = sessions.get(payload.session_id)
    if not session:
        raise HTTPException(status_code=404, detail="GCP OAuth session not found or expired.")
    if session.get("status") == "completed":
        return {
            "status": "valid",
            "project_id": session.get("project_id"),
            "project_name": session.get("project_name", session.get("project_id")),
            "session_id": payload.session_id,
        }
    if payload.state != session.get("state"):
        raise HTTPException(status_code=400, detail="Invalid OAuth state.")

    token_resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": payload.code,
            "client_id": settings.gcp_oauth_client_id,
            "client_secret": settings.gcp_oauth_client_secret,
            "redirect_uri": settings.gcp_oauth_redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": session["code_verifier"],
        },
        timeout=30,
    )
    if token_resp.status_code != 200:
        raise HTTPException(status_code=401, detail=f"OAuth code exchange failed: {token_resp.text}")
    token_data = token_resp.json()
    access_token = token_data.get("access_token")
    if not access_token:
        raise HTTPException(status_code=401, detail="No access token returned by Google.")

    session.update({
        "status": "completed",
        "access_token": access_token,
        "refresh_token": token_data.get("refresh_token"),
        "verified_at": datetime.now(timezone.utc),
        "expires_at": datetime.now(timezone.utc) + timedelta(seconds=int(token_data.get("expires_in", 3600))),
    })
    project_id = session.get("project_id")
    if project_id:
        proj_resp = requests.get(
            f"https://cloudresourcemanager.googleapis.com/v1/projects/{project_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
        )
        if proj_resp.status_code == 200:
            session["project_name"] = proj_resp.json().get("name", project_id)
    return {
        "status": "valid",
        "project_id": project_id,
        "project_name": session.get("project_name"),
        "session_id": payload.session_id,
    }


@router.get("/auth/gcp/oauth-status/{gcp_session_id}")
def gcp_oauth_status(gcp_session_id: str, handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    sessions = _tool_state(handle)["gcp_oauth_sessions"]
    session = sessions.get(gcp_session_id)
    if not session:
        raise HTTPException(status_code=404, detail="GCP OAuth session not found.")
    response = {
        "session_id": gcp_session_id,
        "status": session.get("status", "pending"),
        "project_id": session.get("project_id"),
    }
    if session.get("status") == "completed":
        response["project_name"] = session.get("project_name")
    return response


@router.get("/auth/gcp/projects/{gcp_session_id}")
def gcp_list_projects(gcp_session_id: str, handle: SessionHandle = Depends(get_session)) -> List[Dict[str, Any]]:
    sessions = _tool_state(handle)["gcp_oauth_sessions"]
    session = sessions.get(gcp_session_id)
    if not session or session.get("status") != "completed":
        raise HTTPException(status_code=401, detail="GCP session is not authenticated.")
    access_token = session["access_token"]

    projects: List[dict] = []
    page_token = None
    while True:
        params = {"pageToken": page_token} if page_token else {}
        resp = requests.get(
            "https://cloudresourcemanager.googleapis.com/v1/projects",
            headers={"Authorization": f"Bearer {access_token}"},
            params=params,
            timeout=30,
        )
        if resp.status_code != 200:
            if projects:
                break
            raise HTTPException(status_code=resp.status_code, detail=f"Failed to list GCP projects: {resp.text}")
        data = resp.json()
        projects.extend(data.get("projects", []))
        page_token = data.get("nextPageToken")
        if not page_token:
            break

    return sorted(
        [
            {
                "project_id": p.get("projectId"),
                "display_name": p.get("name", p.get("projectId")),
                "project_number": p.get("projectNumber"),
            }
            for p in projects
            if p.get("lifecycleState") == "ACTIVE"
        ],
        key=lambda x: (x.get("display_name") or "").lower(),
    )


# ---------------------------------------------------------------------------
# Azure assessment (uses global session credential)
# ---------------------------------------------------------------------------

class AzureAssessmentRequest(BaseModel):
    subscription_ids: Optional[List[str]] = None


def _update_progress(jobs: Dict[str, Any], job_id: str, step: str, percentage: int, message: str = "") -> None:
    job = jobs.get(job_id)
    if not job:
        return
    job["progress"] = {"step": step, "percentage": percentage, "message": message}


def _run_azure_assessment(
    jobs: Dict[str, Any],
    job_id: str,
    credential,
    subscription_ids: Optional[List[str]],
    tenant_id: Optional[str],
    msal_cache_blob: str,
    subscriptions: List[Dict[str, Any]],
    username: Optional[str],
) -> None:
    start = time.time()
    try:
        _update_progress(jobs, job_id, "Authenticating", 5, "Authenticating with Azure...")
        file_path = assessment_script.run_assessment_with_credential(
            credential=credential,
            subscription_ids=subscription_ids,
            tenant_id=tenant_id,
            msal_cache_blob=msal_cache_blob,
            subscriptions=subscriptions,
            username=username,
        )
        if not file_path or not os.path.exists(file_path):
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = "Assessment did not produce a file."
            return
        duration_sec = int(time.time() - start)
        duration_str = f"{duration_sec // 60}m {duration_sec % 60}s" if duration_sec > 60 else f"{duration_sec}s"
        _update_progress(jobs, job_id, "Completed", 100, f"Assessment complete ({duration_str}).")
        jobs[job_id]["status"] = "completed"
        jobs[job_id]["duration"] = duration_str
        jobs[job_id]["result"] = {
            "status": "success",
            "file_path": os.path.abspath(file_path),
            "file_name": os.path.basename(file_path),
            "duration": duration_str,
        }
    except Exception as exc:
        log.exception("Azure assessment job %s failed", job_id)
        jobs[job_id]["status"] = "failed"
        jobs[job_id]["error"] = str(exc)


@router.post("/assess")
def assess_azure(
    request: AzureAssessmentRequest,
    background_tasks: BackgroundTasks,
    handle: SessionHandle = Depends(get_session),
    credential=Depends(get_authenticated_credential),
) -> Dict[str, Any]:
    jobs = _tool_state(handle)["assessment_jobs"]
    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "status": "running",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "type": "azure",
        "progress": {"step": "Queued", "percentage": 0, "message": "Assessment queued..."},
    }
    sub_ids = request.subscription_ids
    if not sub_ids:
        selected = handle.data.get("selected_source_sub")
        if selected:
            sub_ids = [selected]

    auth = handle.auth
    tenant_id = auth.authenticated_tenant_id or auth.tenant_id
    subscriptions = auth.profile.get("subscriptions", [])
    if not tenant_id and sub_ids:
        for sub in subscriptions:
            if sub.get("id") in sub_ids and sub.get("tenant_id"):
                tenant_id = sub["tenant_id"]
                break

    msal_cache_blob = auth.cache.serialize() if auth.cache else ""
    if not msal_cache_blob:
        raise HTTPException(
            status_code=500,
            detail="Global Azure session has no MSAL cache. Sign out and back in.",
        )

    username = auth.profile.get("username")

    background_tasks.add_task(
        _run_azure_assessment,
        jobs,
        job_id,
        credential,
        sub_ids,
        tenant_id,
        msal_cache_blob,
        subscriptions,
        username,
    )
    return {"status": "accepted", "job_id": job_id}


# ---------------------------------------------------------------------------
# AWS assessment
# ---------------------------------------------------------------------------

class AwsAssessmentRequest(BaseModel):
    aws_access_key_id: str
    aws_secret_access_key: str
    aws_session_token: Optional[str] = None
    region_name: Optional[str] = None
    region_names: Optional[List[str]] = None


def _run_aws_assessment(jobs: Dict[str, Any], job_id: str, payload: Dict[str, Any]) -> None:
    start = time.time()
    try:
        regions = payload.get("region_names") or (
            [payload.get("region_name")] if payload.get("region_name") else []
        )
        if not regions:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = "No AWS regions specified."
            return

        all_resources: List[Any] = []
        total = len(regions)

        def _process(region_info):
            idx, region = region_info
            base_pct = 10 + int((idx / total) * 80)
            step_size = int(80 / total) if total else 0

            def _cb(step: str, pct: int, msg: str):
                global_pct = base_pct + int((pct / 100) * step_size)
                _update_progress(jobs, job_id, step, global_pct, f"[{region}] {msg}")

            _update_progress(jobs, job_id, "Extracting", base_pct, f"Scanning region {region} ({idx + 1}/{total})")
            extractor = aws_assessment_module.AwsResourceExtractor(
                aws_access_key_id=payload["aws_access_key_id"],
                aws_secret_access_key=payload["aws_secret_access_key"],
                aws_session_token=payload.get("aws_session_token"),
                region_name=region,
            )
            return extractor.extract_resources(progress_callback=_cb)

        with ThreadPoolExecutor(max_workers=min(len(regions), 8)) as pool:
            for resources in pool.map(_process, enumerate(regions)):
                all_resources.extend(resources)

        if not all_resources:
            _update_progress(jobs, job_id, "Completed", 100, "No AWS resources found.")
            jobs[job_id]["status"] = "completed"
            jobs[job_id]["result"] = {
                "status": "warning",
                "message": "No resources found in the specified regions.",
                "file_path": None,
            }
            return

        duration_sec = int(time.time() - start)
        duration_str = f"{duration_sec // 60}m {duration_sec % 60}s" if duration_sec > 60 else f"{duration_sec}s"
        _update_progress(jobs, job_id, "Reporting", 90, "Generating Excel report...")
        file_path = aws_assessment_module.generate_aws_report(all_resources, duration=duration_str)
        _update_progress(jobs, job_id, "Completed", 100, f"AWS assessment complete ({duration_str}).")
        jobs[job_id]["status"] = "completed"
        jobs[job_id]["duration"] = duration_str
        jobs[job_id]["result"] = {
            "status": "success",
            "file_path": os.path.abspath(file_path),
            "file_name": os.path.basename(file_path),
            "duration": duration_str,
        }
    except Exception as exc:
        log.exception("AWS assessment job %s failed", job_id)
        jobs[job_id]["status"] = "failed"
        jobs[job_id]["error"] = str(exc)


@router.post("/assess-aws")
def assess_aws(
    request: AwsAssessmentRequest,
    background_tasks: BackgroundTasks,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    jobs = _tool_state(handle)["assessment_jobs"]
    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "status": "running",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "type": "aws",
        "progress": {"step": "Queued", "percentage": 0, "message": "AWS assessment queued..."},
    }
    background_tasks.add_task(_run_aws_assessment, jobs, job_id, request.model_dump())
    return {"status": "accepted", "job_id": job_id}


# ---------------------------------------------------------------------------
# GCP assessment
# ---------------------------------------------------------------------------

class GcpAssessmentRequest(BaseModel):
    project_id: Optional[str] = None
    project_ids: Optional[List[str]] = None
    credentials_json: Optional[str] = None
    gcp_session_id: Optional[str] = None


def _run_gcp_assessment(
    jobs: Dict[str, Any],
    gcp_sessions: Dict[str, Any],
    job_id: str,
    payload: Dict[str, Any],
) -> None:
    start = time.time()
    try:
        from app.tools.assessment.service import gcp_assessment as gcp_module
        from google.oauth2.credentials import Credentials as UserCredentials

        project_ids = payload.get("project_ids") or (
            [payload["project_id"]] if payload.get("project_id") else []
        )
        gcp_session_id = payload.get("gcp_session_id")
        credentials_json = payload.get("credentials_json")

        if gcp_session_id:
            gcp_session = gcp_sessions.get(gcp_session_id)
            if not gcp_session or gcp_session.get("status") != "completed":
                raise RuntimeError("Invalid or expired GCP OAuth session.")
            credentials = UserCredentials(token=gcp_session["access_token"])
            extractor_credentials = credentials
        elif credentials_json:
            credentials_dict = json_lib.loads(credentials_json)
            extractor_credentials = None
        else:
            raise RuntimeError("Missing GCP credentials.")

        _update_progress(jobs, job_id, "Extracting", 10, f"Scanning {len(project_ids)} project(s)...")
        all_resources: List[Any] = []
        total = len(project_ids)
        for idx, project_id in enumerate(project_ids):
            pct = 15 + int((idx / total) * 65)
            _update_progress(jobs, job_id, "Extracting", pct, f"Scanning project {project_id} ({idx + 1}/{total})")
            if extractor_credentials is not None:
                project_extractor = gcp_module.GcpResourceExtractor(
                    project_ids=[project_id], credentials=extractor_credentials
                )
            else:
                project_extractor = gcp_module.GcpResourceExtractor(
                    project_ids=[project_id], credentials_json=credentials_dict
                )
            all_resources.extend(project_extractor.extract_resources())

        if not all_resources:
            _update_progress(jobs, job_id, "Completed", 100, "No GCP resources found.")
            jobs[job_id]["status"] = "completed"
            jobs[job_id]["result"] = {
                "status": "warning",
                "message": "No GCP resources found. Ensure the Cloud Asset API is enabled.",
                "file_path": None,
            }
            return

        duration_sec = int(time.time() - start)
        duration_str = f"{duration_sec // 60}m {duration_sec % 60}s" if duration_sec > 60 else f"{duration_sec}s"
        _update_progress(jobs, job_id, "Reporting", 80, "Generating Excel report...")
        file_path = gcp_module.generate_gcp_report(all_resources, duration=duration_str)
        if not file_path:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = "Failed to generate GCP report file."
            return

        _update_progress(jobs, job_id, "Completed", 100, f"GCP assessment complete ({duration_str}).")
        jobs[job_id]["status"] = "completed"
        jobs[job_id]["duration"] = duration_str
        jobs[job_id]["result"] = {
            "status": "success",
            "file_path": os.path.abspath(file_path),
            "file_name": os.path.basename(file_path),
            "resource_count": len(all_resources),
            "duration": duration_str,
        }
    except Exception as exc:
        log.exception("GCP assessment job %s failed", job_id)
        jobs[job_id]["status"] = "failed"
        jobs[job_id]["error"] = str(exc)


@router.post("/assess-gcp")
def assess_gcp(
    request: GcpAssessmentRequest,
    background_tasks: BackgroundTasks,
    handle: SessionHandle = Depends(get_session),
) -> Dict[str, Any]:
    state = _tool_state(handle)
    jobs = state["assessment_jobs"]
    gcp_sessions = state["gcp_oauth_sessions"]
    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "status": "running",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "type": "gcp",
        "progress": {"step": "Queued", "percentage": 0, "message": "GCP assessment queued..."},
    }
    background_tasks.add_task(_run_gcp_assessment, jobs, gcp_sessions, job_id, request.model_dump())
    return {"status": "accepted", "job_id": job_id}


# ---------------------------------------------------------------------------
# Job status + cancellation
# ---------------------------------------------------------------------------

@router.get("/jobs/{job_id}")
def get_job_status(job_id: str, handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    jobs = _tool_state(handle)["assessment_jobs"]
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    # Strip non-serialisable fields (e.g. subprocess handles, locks).
    return {k: v for k, v in job.items() if k != "process"}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, handle: SessionHandle = Depends(get_session)) -> Dict[str, str]:
    jobs = _tool_state(handle)["assessment_jobs"]
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    process = job.get("process")
    if process is not None:
        try:
            process.terminate()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to cancel: {exc}") from exc
    job["status"] = "cancelled"
    return {"status": "cancelled"}


# ---------------------------------------------------------------------------
# AI analysis + chat
# ---------------------------------------------------------------------------

class AnalyzeRequest(BaseModel):
    file_path: str


class ChatRequest(BaseModel):
    conversation_id: str
    message: str


def _openai_client() -> openai.AzureOpenAI:
    return openai.AzureOpenAI(
        azure_endpoint=AzureOpenAIConfig.ENDPOINT,
        api_key=AzureOpenAIConfig.API_KEY,
        api_version=AzureOpenAIConfig.API_VERSION,
    )


@router.post("/analyze")
def analyze_report(request: AnalyzeRequest, handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    if not os.path.exists(request.file_path):
        raise HTTPException(status_code=404, detail="Excel report not found.")

    excel_file = pd.ExcelFile(request.file_path)
    combined = ""
    for sheet_name in excel_file.sheet_names:
        df = pd.read_excel(request.file_path, sheet_name=sheet_name)
        csv_data = df.to_csv(index=False)
        combined += f"\n\n=== {sheet_name} ===\n{csv_data[:AIAnalysisConfig.MAX_CHARS_PER_SHEET]}"
    if len(combined) > AIAnalysisConfig.MAX_COMBINED_SUMMARY_CHARS:
        combined = combined[: AIAnalysisConfig.MAX_COMBINED_SUMMARY_CHARS] + "\n...(truncated)"

    prompt = AIAnalysisConfig.ANALYSIS_PROMPT_TEMPLATE.format(combined_summary=combined)
    response = _openai_client().chat.completions.create(
        model=AzureOpenAIConfig.DEPLOYMENT_NAME,
        messages=[
            {"role": "system", "content": AIAnalysisConfig.SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
    )
    analysis = response.choices[0].message.content
    conversation_id = str(uuid.uuid4())
    _tool_state(handle)["chat_sessions"][conversation_id] = {
        "file_path": request.file_path,
        "data_summary": combined,
        "history": [
            {"role": "system", "content": AIAnalysisConfig.SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": analysis},
        ],
    }
    return {"status": "success", "analysis": analysis, "conversation_id": conversation_id}


@router.post("/chat")
def chat(request: ChatRequest, handle: SessionHandle = Depends(get_session)) -> Dict[str, str]:
    chat_sessions = _tool_state(handle)["chat_sessions"]
    session = chat_sessions.get(request.conversation_id)
    if not session:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    session["history"].append({"role": "user", "content": request.message})
    messages = [
        {
            "role": "system",
            "content": (
                f"You are a helpful Azure Migration Architect. Here is the assessment data context:\n\n"
                f"{session['data_summary'][:AIAnalysisConfig.MAX_DATA_CONTEXT_CHARS]}"
            ),
        },
    ] + session["history"][-AIAnalysisConfig.MAX_CHAT_HISTORY_MESSAGES:]

    response = _openai_client().chat.completions.create(
        model=AzureOpenAIConfig.DEPLOYMENT_NAME, messages=messages
    )
    ai_response = response.choices[0].message.content
    session["history"].append({"role": "assistant", "content": ai_response})
    return {"status": "success", "response": ai_response}


# ---------------------------------------------------------------------------
# Architecture diagrams
# ---------------------------------------------------------------------------

class ArchitectureRequest(BaseModel):
    file_path: str
    diagram_type: str = "network"
    cloud_type: Optional[str] = None


@router.post("/generate-architecture")
def generate_architecture(request: ArchitectureRequest) -> Dict[str, Any]:
    if not os.path.exists(request.file_path):
        raise HTTPException(status_code=404, detail="Excel report not found.")
    result = architecture_generator.generate_architecture_diagram(
        file_path=request.file_path,
        diagram_type=request.diagram_type,
        cloud_type=request.cloud_type,
    )
    return {"status": "success", **result}


@router.post("/generate-architecture-upload")
async def generate_architecture_upload(
    file: UploadFile = File(...),
    diagram_type: str = Form("network"),
    cloud_type: Optional[str] = Form(None),
) -> Dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Only .xlsx files are supported.")

    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx", prefix="diagram_upload_") as tmp:
            tmp.write(await file.read())
            tmp_path = tmp.name
        result = architecture_generator.generate_architecture_diagram(
            file_path=tmp_path,
            diagram_type=diagram_type,
            cloud_type=cloud_type,
        )
        return {"status": "success", "uploaded_file_name": file.filename, **result}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Report download
# ---------------------------------------------------------------------------

@router.get("/download")
def download_report(file_path: str) -> FileResponse:
    requested = os.path.abspath(file_path)
    file_name = os.path.basename(requested)
    allowed_prefixes = (
        f"{ExcelExportConfig.FILE_NAME_PREFIX}_",
        "AWS_Assessment_",
        "gcp_to_azure_assessment_",
    )
    if not file_name.lower().endswith(".xlsx") or not file_name.startswith(allowed_prefixes):
        raise HTTPException(status_code=403, detail="Access denied.")

    allowed_dirs = [
        os.path.abspath(tempfile.gettempdir()),
        os.path.abspath(os.getcwd()),
    ]
    if not any(os.path.commonpath([requested, d]) == d for d in allowed_dirs):
        raise HTTPException(status_code=403, detail="Access denied.")
    if not os.path.isfile(requested):
        raise HTTPException(status_code=404, detail="File not found.")

    return FileResponse(
        requested,
        filename=file_name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
