"""Global Azure device-code authentication.

This is the single source of truth for Azure sign-in across all tools in
the orchestrator. The flow:

  1. POST /api/auth/device-code -> returns a user_code + verification_uri
  2. The user opens the URL in a browser and enters the code.
  3. The frontend polls GET /api/auth/device-code/poll until authenticated.
  4. On success, a session is created. The session id is returned to the
     frontend and propagated as the `session-id` header on subsequent
     requests, including those routed to tool sub-apps.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, Optional

import msal
from azure.core.credentials import AccessToken, TokenCredential
from azure.core.exceptions import ClientAuthenticationError
from fastapi import HTTPException

from app.config import Settings

log = logging.getLogger(__name__)


class SessionCredential(TokenCredential):
    """Adapter that lets Azure SDK clients reuse an MSAL token cache."""

    def __init__(self, msal_app: msal.PublicClientApplication, account: dict, arm_scope: str):
        self._msal_app = msal_app
        self._account = account
        self._arm_scope = arm_scope

    def get_token(self, *scopes: str, **_: Any) -> AccessToken:
        effective_scopes = list(scopes) or [self._arm_scope]
        result = self._msal_app.acquire_token_silent(effective_scopes, account=self._account)
        if not result or "access_token" not in result:
            raise ClientAuthenticationError(
                message="The device-code session is no longer authenticated."
            )
        expires_on = int(
            result.get("expires_on") or (time.time() + int(result.get("expires_in", 3600)))
        )
        return AccessToken(result["access_token"], expires_on)


def _fetch_subscriptions(access_token: str) -> list[dict]:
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


def _normalize_tenant_id(tenant_id: Optional[str]) -> Optional[str]:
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


class AzureAuthSession:
    """Per-device-code state machine. Owned by either pending_flows or sessions."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self.requested_tenant_id: Optional[str] = None
        self.tenant_id: Optional[str] = None
        self.authenticated_tenant_id: Optional[str] = None
        self.pending_login_id: Optional[str] = None
        self.pending_flow: Optional[dict] = None
        self.cache = msal.SerializableTokenCache()
        self.msal_app: Optional[msal.PublicClientApplication] = None
        self.account: Optional[dict] = None
        self.profile: Dict[str, Any] = self._empty_profile()

    @staticmethod
    def _empty_profile() -> Dict[str, Any]:
        return {
            "authenticated": False,
            "requested_tenant_id": None,
            "tenant_id": None,
            "authenticated_tenant_id": None,
            "tenant_filter_warning": None,
            "tenant_context_warning": None,
            "username": None,
            "subscriptions": [],
        }

    def _build_app(self, tenant: str) -> None:
        authority = f"https://login.microsoftonline.com/{tenant}"
        self.msal_app = msal.PublicClientApplication(
            self._settings.azure_public_client_id,
            authority=authority,
            token_cache=self.cache,
        )

    def start_device_code(self, tenant_id: Optional[str]) -> dict:
        self.requested_tenant_id = _normalize_tenant_id(tenant_id)
        authority_tenant = self.requested_tenant_id or "organizations"
        try:
            self._build_app(authority_tenant)
            flow = self.msal_app.initiate_device_flow(scopes=[self._settings.arm_scope])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if "user_code" not in flow:
            detail = flow.get("error_description") or flow.get("error") \
                or "Failed to start Azure device-code flow."
            raise HTTPException(status_code=500, detail=detail)

        self.tenant_id = authority_tenant if authority_tenant != "organizations" else None
        self.pending_login_id = str(uuid.uuid4())
        self.pending_flow = flow
        self.profile = self._empty_profile()
        self.profile["requested_tenant_id"] = self.requested_tenant_id
        self.profile["tenant_id"] = self.tenant_id
        return {
            "login_id": self.pending_login_id,
            "user_code": flow["user_code"],
            "verification_uri": flow["verification_uri"],
            "expires_in": flow["expires_in"],
            "message": flow["message"],
        }

    def poll_device_code(self, login_id: str) -> dict:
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
            raise HTTPException(
                status_code=500, detail="Azure login succeeded but no account was returned."
            )

        result_home = result.get("home_account_id")
        matched = None
        if result_home:
            for acc in accounts:
                if acc.get("home_account_id") == result_home:
                    matched = acc
                    break
        self.account = matched or accounts[0]

        claims = result.get("id_token_claims", {}) or {}
        signed_in_tid = claims.get("tid")
        self.authenticated_tenant_id = signed_in_tid

        subscriptions = _fetch_subscriptions(result["access_token"])
        tenant_context_warning = None
        tenant_filter_warning = None

        requested_tid = (self.requested_tenant_id or "").lower()
        if requested_tid and requested_tid not in {"organizations", "common", "consumers"}:
            if signed_in_tid and signed_in_tid.lower() != requested_tid:
                tenant_context_warning = (
                    f"Signed-in tenant '{signed_in_tid}' differs from requested tenant "
                    f"'{self.requested_tenant_id}'. Continuing with subscription-based "
                    "tenant filtering."
                )

            with_tid = [sub for sub in subscriptions if sub.get("tenant_id")]
            if with_tid:
                subscriptions = [
                    sub for sub in subscriptions
                    if (sub.get("tenant_id") or "").lower() == requested_tid
                ]
            else:
                tenant_filter_warning = (
                    "Subscription tenant IDs were not returned by Azure. Showing accessible "
                    "subscriptions from the authenticated session."
                )

            if not subscriptions:
                self.pending_login_id = None
                self.pending_flow = None
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"No subscriptions were found in requested tenant "
                        f"'{self.requested_tenant_id}' for this account."
                    ),
                )

        username = (
            claims.get("preferred_username")
            or self.account.get("username")
            or "Authenticated account"
        )

        self.profile.update({
            "authenticated": True,
            "requested_tenant_id": self.requested_tenant_id,
            "tenant_id": self.tenant_id,
            "authenticated_tenant_id": self.authenticated_tenant_id,
            "tenant_filter_warning": tenant_filter_warning,
            "tenant_context_warning": tenant_context_warning,
            "username": username,
            "subscriptions": subscriptions,
        })
        self.pending_login_id = None
        self.pending_flow = None
        return {"authenticated": True, "profile": self.profile}

    def get_credential(self) -> SessionCredential:
        if not self.profile["authenticated"] or not self.msal_app or not self.account:
            raise HTTPException(status_code=401, detail="You are not authenticated.")
        return SessionCredential(self.msal_app, self.account, self._settings.arm_scope)

    def ensure_subscription_available(self, subscription_id: str) -> None:
        ids = {item["id"] for item in self.profile.get("subscriptions", [])}
        if subscription_id not in ids:
            raise HTTPException(
                status_code=400,
                detail=f"Subscription {subscription_id} is not available in this login.",
            )


class GlobalAuthManager:
    """Owns pending device-code flows and the active session store.

    Sessions are dicts keyed by session_id with this shape::

        {
            "auth": AzureAuthSession,
            "selected_source_sub": Optional[str],
            "selected_target_sub": Optional[str],
            "tool_state": dict[str, Any],     # per-tool scratch space
            "created_at": float,
        }
    """

    def __init__(self, settings: Settings, store):
        self._settings = settings
        self._store = store
        self._pending_lock = threading.Lock()
        self._pending_flows: Dict[str, AzureAuthSession] = {}

    @property
    def store(self):
        return self._store

    def start_device_code(self, tenant_id: Optional[str]) -> dict:
        auth = AzureAuthSession(self._settings)
        result = auth.start_device_code(tenant_id)
        with self._pending_lock:
            self._pending_flows[result["login_id"]] = auth
        return result

    def poll_device_code(self, login_id: str) -> dict:
        with self._pending_lock:
            auth = self._pending_flows.get(login_id)
        if not auth:
            raise HTTPException(status_code=404, detail="Device-code flow not found or expired.")

        result = auth.poll_device_code(login_id)
        if not result.get("authenticated"):
            return result

        session_id = secrets.token_urlsafe(32)
        self._store.set(
            session_id,
            {
                "auth": auth,
                "selected_source_sub": None,
                "selected_target_sub": None,
                "tool_state": {},
                "created_at": time.time(),
            },
        )
        with self._pending_lock:
            self._pending_flows.pop(login_id, None)
        result["session_id"] = session_id
        return result

    def get_session(self, session_id: str) -> Dict[str, Any]:
        session = self._store.get(session_id)
        if not session:
            raise HTTPException(
                status_code=401, detail="Invalid or expired session. Please sign in again."
            )
        return session

    def select_subscriptions(self, session_id: str, source_sub: str, target_sub: str) -> dict:
        session = self.get_session(session_id)
        auth: AzureAuthSession = session["auth"]
        auth.ensure_subscription_available(source_sub)
        auth.ensure_subscription_available(target_sub)
        session["selected_source_sub"] = source_sub
        session["selected_target_sub"] = target_sub
        self._store.set(session_id, session)
        return {
            "source_sub": source_sub,
            "target_sub": target_sub,
        }

    def logout(self, session_id: str) -> None:
        self._store.delete(session_id)
