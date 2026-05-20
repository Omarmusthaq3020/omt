"""FastAPI dependencies that every tool router uses to attach to the global session."""

from dataclasses import dataclass
from typing import Any, Dict, Optional

from fastapi import Depends, Header, HTTPException, Request

from app.auth.global_auth import AzureAuthSession, GlobalAuthManager


@dataclass
class SessionHandle:
    """Wraps a session record together with its id so handlers can mutate state."""
    id: str
    data: Dict[str, Any]

    @property
    def auth(self) -> AzureAuthSession:
        return self.data["auth"]


def get_auth_manager(request: Request) -> GlobalAuthManager:
    manager: Optional[GlobalAuthManager] = getattr(request.app.state, "auth_manager", None)
    if manager is None:
        raise HTTPException(status_code=500, detail="Auth manager is not initialised.")
    return manager


def get_session(
    session_id: Optional[str] = Header(default=None, alias="session-id"),
    manager: GlobalAuthManager = Depends(get_auth_manager),
) -> SessionHandle:
    if not session_id:
        raise HTTPException(status_code=401, detail="Missing session. Please sign in.")
    data = manager.get_session(session_id)
    return SessionHandle(id=session_id, data=data)


def get_authenticated_credential(handle: SessionHandle = Depends(get_session)):
    return handle.auth.get_credential()


def require_selected_subscriptions(handle: SessionHandle = Depends(get_session)) -> Dict[str, str]:
    source_sub = handle.data.get("selected_source_sub")
    target_sub = handle.data.get("selected_target_sub")
    if not source_sub or not target_sub:
        raise HTTPException(
            status_code=400,
            detail="Source and target subscriptions must be selected before using this tool.",
        )
    return {"source_sub": source_sub, "target_sub": target_sub}
