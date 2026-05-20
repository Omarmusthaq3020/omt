"""Global authentication endpoints exposed under /api/auth.

These are the only endpoints in the whole orchestrator that perform Azure
sign-in. Every tool consumes the resulting session through the dependencies
in app.auth.dependencies.
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth.dependencies import SessionHandle, get_auth_manager, get_session
from app.auth.global_auth import GlobalAuthManager

router = APIRouter(prefix="/api/auth", tags=["auth"])


class DeviceCodeStartRequest(BaseModel):
    tenant_id: Optional[str] = None


class SubscriptionSelection(BaseModel):
    source_sub: str
    target_sub: str


@router.post("/device-code")
def start_device_code(
    payload: DeviceCodeStartRequest,
    manager: GlobalAuthManager = Depends(get_auth_manager),
) -> Dict[str, Any]:
    return manager.start_device_code(payload.tenant_id)


@router.get("/device-code/poll")
def poll_device_code(
    login_id: str,
    manager: GlobalAuthManager = Depends(get_auth_manager),
) -> Dict[str, Any]:
    return manager.poll_device_code(login_id)


@router.get("/state")
def auth_state(handle: SessionHandle = Depends(get_session)) -> Dict[str, Any]:
    return {
        **handle.auth.profile,
        "selected_source_sub": handle.data.get("selected_source_sub"),
        "selected_target_sub": handle.data.get("selected_target_sub"),
    }


@router.post("/subscriptions")
def select_subscriptions(
    payload: SubscriptionSelection,
    handle: SessionHandle = Depends(get_session),
    manager: GlobalAuthManager = Depends(get_auth_manager),
) -> Dict[str, Any]:
    return manager.select_subscriptions(handle.id, payload.source_sub, payload.target_sub)


@router.delete("/session")
def logout(
    handle: SessionHandle = Depends(get_session),
    manager: GlobalAuthManager = Depends(get_auth_manager),
) -> Dict[str, str]:
    manager.logout(handle.id)
    return {"status": "logged_out"}
