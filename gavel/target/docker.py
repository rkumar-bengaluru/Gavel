"""DockerTarget: one `docker exec` per call into a running container; nothing of Gavel is installed there."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess

from gavel.target.base import TargetError, TargetGone
from gavel.target.remote import RemoteTarget


def _client() -> tuple[str, str]:
    """The docker binary and daemon address, fixed now: the call's env (PATH, HOME, DOCKER_*) cannot redirect them."""
    exe = shutil.which("docker")
    if exe is None:
        raise RuntimeError("docker client not found")
    host = os.environ.get("DOCKER_HOST") or subprocess.run(
        [exe, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        check=True, capture_output=True, text=True).stdout.strip()
    return exe, host


_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock")


def isolation_of(info: object, container_id: str) -> str:
    """One `docker inspect` object judged: "ok", or the first failing rule. Anything malformed fails closed. Any
    mount at all is refused (a local volume can bind a host folder); `--tmpfs` (HostConfig.Tmpfs) is memory only.
    `container_id` must be a hex prefix of the inspected Id: a name can later be re-pointed at another container."""
    try:
        hc, mounts = info["HostConfig"], info["Mounts"]  # type: ignore[index]
        if not (re.fullmatch("[0-9a-f]+", container_id) and info["Id"].startswith(container_id)):  # type: ignore[index]
            return "no:not_an_id"
        if hc["Privileged"] is not False:
            return "no:privileged"
        if any(m["Type"] == "bind" for m in mounts):
            return "no:bind_mount"
        if any(m["Destination"] in _SOCKETS or str(m.get("Source", "")).endswith("docker.sock") for m in mounts):
            return "no:docker_socket"
        rules = (("no:mount", mounts), ("no:cap_add", hc.get("CapAdd")), ("no:device", hc.get("Devices")),
                 ("no:host_network", hc["NetworkMode"] == "host"), ("no:host_pid", hc["PidMode"] == "host"),
                 ("no:host_ipc", hc.get("IpcMode") == "host"), ("no:host_uts", hc.get("UTSMode") == "host"),
                 ("no:host_userns", hc.get("UsernsMode") == "host"),
                 ("no:shared_namespace", any(str(hc.get(k) or "").startswith("container:")
                                             for k in ("NetworkMode", "PidMode", "IpcMode"))),
                 ("no:unconfined", any("unconfined" in o or o in ("label=disable", "label:disable")
                                       for o in hc.get("SecurityOpt") or ())))
        return next((code for code, bad in rules if bad), "ok")
    except (KeyError, TypeError, AttributeError):
        return "no:inspect"


def _inspect(docker: list[str], container_id: str) -> tuple[dict | None, str]:
    r = subprocess.run([*docker, "inspect", "--type", "container", container_id], check=False, capture_output=True,
                       text=True)
    try:
        (info,) = json.loads(r.stdout) if r.returncode == 0 else ()
    except ValueError:
        return None, r.stderr.strip() or "malformed docker inspect output"
    return (info, "") if isinstance(info, dict) else (None, "malformed docker inspect output")


def docker_isolation(container_id: str) -> str:
    """M3 C: whether the container is disposable enough to take writes (fail closed on any error)."""
    try:
        exe, host = _client()
        info, _ = _inspect([exe, "-H", host], container_id)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return "no:inspect"
    return isolation_of(info, container_id)


class DockerTarget(RemoteTarget):
    kind = "docker"

    def __init__(self, container_id: str, home: str, *, user: str | None = None):
        self.home, self._id, self._user = home, container_id, user
        exe, host = _client()
        self._docker = [exe, "-H", host]
        info, err = _inspect(self._docker, container_id)
        if info is None:
            raise TargetGone(f"container {container_id}: {err}")
        self.identity = {"container_id": container_id, "image_digest": str(info.get("Image", "")),
                         "isolation": isolation_of(info, container_id)}

    async def _alive(self) -> bool:
        proc = await asyncio.create_subprocess_exec(
            *self._docker, "inspect", "--format", "{{.State.Running}}", self._id,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        return proc.returncode == 0 and out.strip() == b"true"

    def _gone(self) -> str:
        return f"container {self._id} is not running"

    def _cwd_failed(self, code: int, err: bytes) -> bool:
        return code == 127 and b"chdir to cwd" in err

    def _client_env(self, env: dict[str, str]) -> dict:
        return {**os.environ, **env}

    def _argv(self, argv: list[str], cwd: str, secs: int, env: dict[str, str]) -> list[str]:
        if any(name.startswith("DOCKER_") for name in env):  # would reconfigure the client (TLS, config)
            raise TargetError("bad_arg", "DOCKER_* variables cannot be passed to a docker target")
        return [*self._docker, "exec", "-i", *(["-u", self._user] if self._user else []), "-w", cwd,
                *[a for name in env for a in ("-e", name)],  # values only in the client's own environment
                self._id, "timeout", "-k", "5s", f"{secs}s", *argv]
