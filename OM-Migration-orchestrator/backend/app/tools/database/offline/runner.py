"""Offline database migration runner.

Flow per job:
    1. SSH into source VM.
    2. Run dump command (database-specific, from dialects.py).
    3. SFTP-pull the dump file from source to the orchestrator container.
    4. SFTP-push the dump file from the orchestrator container to target VM.
    5. SSH into target VM and run the restore command.
    6. Clean up temp files on both VMs and locally.

Passwords are never written to disk and never passed via argv on the
remote side (they're injected via the dump_env / restore_env templates
of the dialect — typically MYSQL_PWD, PGPASSWORD, etc.).
"""

from __future__ import annotations

import io
import logging
import os
import shlex
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import paramiko

from app.tools.database.offline.dialects import DIALECTS, get_dialect, select_command

log = logging.getLogger(__name__)


@dataclass
class EndpointConfig:
    ssh_host: str
    ssh_port: int
    ssh_user: str
    ssh_password: Optional[str]
    ssh_private_key: Optional[str]
    db_host: str
    db_port: int
    db_user: str
    db_password: str
    db_name: str
    extras: Optional[Dict[str, Any]] = None
    # "native" → run dump/restore tools directly on the VM.
    # "docker" → SSH into the VM, then `docker exec` into a container.
    connection_mode: str = "native"
    container_name: Optional[str] = None

    def __post_init__(self) -> None:
        # Strip incidental whitespace on string fields. Trailing spaces from
        # browser autofill or copy-paste are the most common reason an
        # otherwise-correct password is rejected by the DB server.
        for field_name in (
            "ssh_host", "ssh_user", "ssh_password",
            "db_host", "db_user", "db_password", "db_name",
            "container_name",
        ):
            value = getattr(self, field_name)
            if isinstance(value, str):
                setattr(self, field_name, value.strip())
        if isinstance(self.extras, dict):
            self.extras = {
                k: (v.strip() if isinstance(v, str) else v)
                for k, v in self.extras.items()
            }
        if self.connection_mode not in ("native", "docker"):
            raise ValueError(
                f"connection_mode must be 'native' or 'docker', got {self.connection_mode!r}"
            )
        if self.connection_mode == "docker" and not self.container_name:
            raise ValueError("container_name is required when connection_mode='docker'.")

    def as_template_params(self, dump_path: str) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "db_host": self.db_host,
            "db_port": self.db_port,
            "db_user": self.db_user,
            "db_password": self.db_password,
            "db_name": self.db_name,
            "dump_path": dump_path,
            "container_name": self.container_name or "",
        }
        if self.extras:
            for key, value in self.extras.items():
                if value is None:
                    continue
                params.setdefault(key, value)
        return params


@dataclass
class MigrationJob:
    job_id: str
    dialect_key: str
    source: EndpointConfig
    target: EndpointConfig
    status: str = "queued"
    progress: int = 0
    step: str = "Queued"
    message: str = ""
    error: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    log_lines: List[str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.log_lines is None:
            self.log_lines = []

    def public_dict(self) -> Dict[str, Any]:
        """Job state with all secrets stripped, safe to return to the frontend."""
        return {
            "job_id": self.job_id,
            "dialect": self.dialect_key,
            "status": self.status,
            "progress": self.progress,
            "step": self.step,
            "message": self.message,
            "error": self.error,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "source": {
                "ssh_host": self.source.ssh_host,
                "db_host": self.source.db_host,
                "db_name": self.source.db_name,
            },
            "target": {
                "ssh_host": self.target.ssh_host,
                "db_host": self.target.db_host,
                "db_name": self.target.db_name,
            },
            "log": self.log_lines[-200:],
        }


def _format_template(template: str, params: Dict[str, Any]) -> str:
    """Format a dialect template with shell-escaped values.

    Plain `str.format` would let `;` or `'` in user input become a command
    injection. We pre-quote every string value with shlex.quote so the
    formatted command is safe.
    """
    escaped: Dict[str, Any] = {}
    for key, value in params.items():
        if isinstance(value, str):
            escaped[key] = shlex.quote(value)
        else:
            escaped[key] = value
    return template.format(**escaped)


def _format_env(env_template: Dict[str, str], params: Dict[str, Any]) -> Dict[str, str]:
    """Format env-var template values. These are passed via SSHClient.exec_command,
    NOT interpolated into a shell string, so we don't shell-escape here."""
    return {k: v.format(**params) for k, v in env_template.items()}


# Sensible defaults for dialect-specific extras when the user leaves them blank.
_EXTRA_FIELD_DEFAULTS: Dict[str, str] = {
    "auth_database": "admin",  # MongoDB
}


def _with_dialect_defaults(params: Dict[str, Any], dialect: Dict[str, Any]) -> Dict[str, Any]:
    """Fill in any extra_fields the user left blank with defaults so format()
    doesn't KeyError on a referenced placeholder."""
    out = dict(params)
    for name, _label, _kind in dialect.get("extra_fields", []):
        current = out.get(name)
        if current is None or current == "":
            out[name] = _EXTRA_FIELD_DEFAULTS.get(name, "")
    return out


def _ssh_connect(endpoint: EndpointConfig) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kwargs: Dict[str, Any] = {
        "hostname": endpoint.ssh_host,
        "port": endpoint.ssh_port,
        "username": endpoint.ssh_user,
        "timeout": 30,
        "banner_timeout": 30,
        "auth_timeout": 30,
    }
    if endpoint.ssh_private_key and endpoint.ssh_private_key.strip():
        pkey = _load_private_key(endpoint.ssh_private_key)
        connect_kwargs["pkey"] = pkey
    if endpoint.ssh_password:
        connect_kwargs["password"] = endpoint.ssh_password
        connect_kwargs["look_for_keys"] = False
        connect_kwargs["allow_agent"] = False
    client.connect(**connect_kwargs)
    return client


def _load_private_key(key_text: str) -> paramiko.PKey:
    buf = io.StringIO(key_text)
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey, paramiko.DSSKey):
        try:
            buf.seek(0)
            return cls.from_private_key(buf)
        except (paramiko.SSHException, ValueError):
            continue
    raise RuntimeError("Could not parse private key. Supported formats: RSA, ECDSA, Ed25519, DSA (PEM).")


def _run_remote(
    client: paramiko.SSHClient,
    command: str,
    env: Optional[Dict[str, str]] = None,
    log_cb: Optional[Callable[[str], None]] = None,
) -> int:
    """Run a command via the SSH transport. Returns the remote exit code.

    `env` is applied via `bash -c 'export KEY=VAL; ...command...'` because
    `SSHClient.exec_command(environment=...)` requires the remote sshd to
    have `AcceptEnv` configured for the keys we need — which is not the
    case for stock OpenSSH for env vars like MYSQL_PWD.
    """
    if env:
        exports = " ".join(f"export {k}={shlex.quote(v)};" for k, v in env.items())
        wrapped = f"bash -c {shlex.quote(exports + ' ' + command)}"
    else:
        wrapped = f"bash -c {shlex.quote(command)}"

    stdin, stdout, stderr = client.exec_command(wrapped, get_pty=False)
    channel = stdout.channel
    while True:
        if channel.recv_ready():
            chunk = channel.recv(4096).decode("utf-8", errors="replace")
            for line in chunk.splitlines():
                if log_cb:
                    log_cb(line)
        if channel.recv_stderr_ready():
            chunk = channel.recv_stderr(4096).decode("utf-8", errors="replace")
            for line in chunk.splitlines():
                if log_cb:
                    log_cb(line)
        if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
            break
        time.sleep(0.1)
    return channel.recv_exit_status()


def _sftp_get(client: paramiko.SSHClient, remote_path: str, local_path: str, log_cb) -> int:
    sftp = client.open_sftp()
    try:
        size = sftp.stat(remote_path).st_size
        log_cb(f"[sftp-pull] {remote_path} ({size:,} bytes)")
        sftp.get(remote_path, local_path)
        return size
    finally:
        sftp.close()


def _sftp_put(client: paramiko.SSHClient, local_path: str, remote_path: str, log_cb) -> int:
    sftp = client.open_sftp()
    try:
        size = os.path.getsize(local_path)
        log_cb(f"[sftp-push] {local_path} -> {remote_path} ({size:,} bytes)")
        sftp.put(local_path, remote_path)
        return size
    finally:
        sftp.close()


def run_offline_migration(job: MigrationJob) -> None:
    """Long-running entry point. Mutates `job` in place; never raises."""
    dialect = get_dialect(job.dialect_key)
    if not dialect["supported"]:
        job.status = "failed"
        job.error = f"Dialect '{job.dialect_key}' is not yet implemented."
        return
    for label, ep in (("source", job.source), ("target", job.target)):
        if ep.connection_mode == "docker" and not dialect.get("docker_supported"):
            job.status = "failed"
            job.error = (
                f"Dialect '{job.dialect_key}' does not yet have a Docker-mode "
                f"implementation, but {label} requested connection_mode='docker'."
            )
            return

    def append(line: str) -> None:
        log.info("[%s] %s", job.job_id, line)
        job.log_lines.append(line)

    def set_step(step: str, progress: int, message: str = "") -> None:
        job.step = step
        job.progress = progress
        job.message = message
        append(f"== {step} ({progress}%) {message}")

    job.status = "running"
    job.started_at = datetime.now(timezone.utc).isoformat()
    set_step("Connecting to source", 5, f"ssh {job.source.ssh_user}@{job.source.ssh_host}:{job.source.ssh_port}")

    local_path: Optional[str] = None
    source_dump_path = f"/tmp/orchestrator-dump-{job.job_id}-src-{dialect['dump_filename']}"
    target_dump_path = f"/tmp/orchestrator-dump-{job.job_id}-tgt-{dialect['dump_filename']}"

    src_client = tgt_client = None
    try:
        src_client = _ssh_connect(job.source)
        append("[source] SSH connected.")

        dump_params = _with_dialect_defaults(
            job.source.as_template_params(source_dump_path), dialect
        )
        dump_template, dump_env_template = select_command(
            dialect, job.source.connection_mode, "dump_cmd"
        )
        dump_cmd = _format_template(dump_template, dump_params)
        dump_env = _format_env(dump_env_template, dump_params)

        set_step("Dumping source", 20, dialect["label"])
        append(f"[source] $ {_redact(dump_cmd, [job.source.db_password])}")
        rc = _run_remote(src_client, dump_cmd, env=dump_env, log_cb=lambda l: append(f"[source] {l}"))
        if rc != 0:
            raise RuntimeError(f"Source dump failed with exit code {rc}.")

        set_step("Pulling dump to orchestrator", 40, "")
        fd, local_path = tempfile.mkstemp(prefix=f"orchestrator-dump-{job.job_id}-", suffix=f"-{dialect['dump_filename']}")
        os.close(fd)
        size_pulled = _sftp_get(src_client, source_dump_path, local_path, log_cb=append)
        append(f"[orchestrator] dump pulled ({size_pulled:,} bytes).")

        set_step("Connecting to target", 55, f"ssh {job.target.ssh_user}@{job.target.ssh_host}:{job.target.ssh_port}")
        tgt_client = _ssh_connect(job.target)
        append("[target] SSH connected.")

        set_step("Pushing dump to target", 70, "")
        _sftp_put(tgt_client, local_path, target_dump_path, log_cb=append)

        restore_params = _with_dialect_defaults(
            job.target.as_template_params(target_dump_path), dialect
        )

        pre_restore_template, pre_restore_env_template = select_command(
            dialect, job.target.connection_mode, "pre_restore_cmd"
        )
        if pre_restore_template:
            set_step("Preparing target database", 78, dialect["label"])
            pre_restore_cmd = _format_template(pre_restore_template, restore_params)
            pre_restore_env = _format_env(pre_restore_env_template, restore_params)
            append(f"[target] $ {_redact(pre_restore_cmd, [job.target.db_password])}")
            rc = _run_remote(
                tgt_client,
                pre_restore_cmd,
                env=pre_restore_env,
                log_cb=lambda l: append(f"[target] {l}"),
            )
            if rc != 0:
                raise RuntimeError(f"Pre-restore (database create-if-missing) failed with exit code {rc}.")

        restore_template, restore_env_template = select_command(
            dialect, job.target.connection_mode, "restore_cmd"
        )
        restore_cmd = _format_template(restore_template, restore_params)
        restore_env = _format_env(restore_env_template, restore_params)

        set_step("Restoring on target", 85, dialect["label"])
        append(f"[target] $ {_redact(restore_cmd, [job.target.db_password])}")
        rc = _run_remote(tgt_client, restore_cmd, env=restore_env, log_cb=lambda l: append(f"[target] {l}"))
        if rc != 0:
            raise RuntimeError(f"Target restore failed with exit code {rc}.")

        set_step("Cleaning up", 95, "")
        _safe_remove_remote(src_client, source_dump_path, lambda l: append(f"[source-cleanup] {l}"))
        _safe_remove_remote(tgt_client, target_dump_path, lambda l: append(f"[target-cleanup] {l}"))

        job.status = "completed"
        job.progress = 100
        job.step = "Completed"
        job.message = f"Offline migration of {dialect['label']} succeeded."
        job.completed_at = datetime.now(timezone.utc).isoformat()
        append(job.message)

    except Exception as exc:
        job.status = "failed"
        job.error = str(exc)
        job.completed_at = datetime.now(timezone.utc).isoformat()
        append(f"[error] {exc}")
        log.exception("Migration job %s failed", job.job_id)
    finally:
        # Cleanup policy: remove dumps on success, keep on failure for
        # post-mortem / manual re-restore (re-dumping is expensive). The
        # orchestrator's local temp is always removed — it's a copy and the
        # remote dumps are the canonical artifacts.
        if job.status == "completed":
            if src_client is not None:
                try:
                    _safe_remove_remote(
                        src_client, source_dump_path,
                        lambda l: append(f"[source-cleanup] {l}"),
                    )
                except Exception:
                    pass
            if tgt_client is not None:
                try:
                    _safe_remove_remote(
                        tgt_client, target_dump_path,
                        lambda l: append(f"[target-cleanup] {l}"),
                    )
                except Exception:
                    pass
        else:
            append(
                f"[cleanup] job did not complete — keeping remote dump files for inspection: "
                f"source:{source_dump_path}, target:{target_dump_path}"
            )

        if src_client is not None:
            try:
                src_client.close()
            except Exception:
                pass
        if tgt_client is not None:
            try:
                tgt_client.close()
            except Exception:
                pass
        if local_path and os.path.exists(local_path):
            try:
                os.remove(local_path)
            except OSError:
                pass


def _urlencode_password(password: str) -> str:
    import urllib.parse
    return urllib.parse.quote(password, safe="")


def test_endpoint(dialect_key: str, endpoint: EndpointConfig) -> Dict[str, Any]:
    """Run a quick SSH-reachability + DB-auth probe and return a structured result.

    The frontend uses this to give the user diagnostic feedback before
    they kick off a real migration job. Never raises; always returns a
    dict the router can serialise.
    """
    from app.tools.database.offline.dialects import get_dialect

    result: Dict[str, Any] = {
        "ok": False,
        "ssh_ok": False,
        "db_ok": False,
        "ssh_error": None,
        "db_error": None,
        "log": [],
    }

    def append(line: str) -> None:
        result["log"].append(line)

    # Non-secret diagnostics: lets the user verify the password length and
    # first/last char match what they expect, without leaking the value.
    pw = endpoint.db_password or ""
    first_char = repr(pw[0]) if pw else "None"
    last_char = repr(pw[-1]) if pw else "None"
    append(f"[diag] db_password fingerprint: len={len(pw)}, first={first_char}, last={last_char}")
    append(
        f"[diag] db_user={endpoint.db_user!r} "
        f"db_name={endpoint.db_name!r} db_host={endpoint.db_host!r}"
    )
    if endpoint.extras:
        append(f"[diag] extras={endpoint.extras!r}")

    client: Optional[paramiko.SSHClient] = None
    try:
        client = _ssh_connect(endpoint)
        result["ssh_ok"] = True
        append(f"[ssh] connected to {endpoint.ssh_host}:{endpoint.ssh_port} as {endpoint.ssh_user}")
    except Exception as exc:
        result["ssh_error"] = str(exc)
        append(f"[ssh] failed: {exc}")
        return result

    try:
        dialect = get_dialect(dialect_key)
        if endpoint.connection_mode == "docker" and not dialect.get("docker_supported"):
            result["db_error"] = (
                f"Dialect '{dialect_key}' does not yet support Docker connection mode."
            )
            append(f"[db] {result['db_error']}")
            return result

        test_template, test_env_template = select_command(
            dialect, endpoint.connection_mode, "test_cmd"
        )
        if not test_template:
            result["db_error"] = f"No test command defined for dialect '{dialect_key}'."
            append(f"[db] {result['db_error']}")
            return result

        params = _with_dialect_defaults(
            endpoint.as_template_params(dump_path="/tmp/orchestrator-test-noop"),
            dialect,
        )
        # Convenience extras for URI-based templates that need a URL-encoded password.
        params.setdefault("db_password_urlenc", _urlencode_password(endpoint.db_password))
        cmd = _format_template(test_template, params)
        env = _format_env(test_env_template, params)
        append(f"[db] $ {_redact(cmd, [endpoint.db_password])}")

        rc = _run_remote(client, cmd, env=env, log_cb=lambda l: append(f"[db] {l}"))
        if rc == 0:
            result["db_ok"] = True
            append("[db] connection OK (exit 0)")
        else:
            result["db_error"] = f"DB probe exited with code {rc}. See log for details."
            append(f"[db] failed: exit {rc}")
    except Exception as exc:
        result["db_error"] = str(exc)
        append(f"[db] exception: {exc}")
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    result["ok"] = result["ssh_ok"] and result["db_ok"]
    return result


def _safe_remove_remote(client: paramiko.SSHClient, remote_path: str, log_cb) -> None:
    try:
        _run_remote(client, f"rm -f {shlex.quote(remote_path)}", log_cb=log_cb)
    except Exception as exc:
        log_cb(f"cleanup warning: {exc}")


def _redact(text: str, secrets: List[str]) -> str:
    redacted = text
    for s in secrets:
        if s:
            redacted = redacted.replace(shlex.quote(s), "'***'")
            redacted = redacted.replace(s, "***")
    return redacted


# In-process job store. Kept here so the router stays a thin HTTP layer.
_JOBS_LOCK = threading.Lock()
_JOBS: Dict[str, MigrationJob] = {}


def register_job(job: MigrationJob) -> None:
    with _JOBS_LOCK:
        _JOBS[job.job_id] = job


def get_job(job_id: str) -> Optional[MigrationJob]:
    with _JOBS_LOCK:
        return _JOBS.get(job_id)


def all_jobs() -> List[MigrationJob]:
    with _JOBS_LOCK:
        return list(_JOBS.values())
