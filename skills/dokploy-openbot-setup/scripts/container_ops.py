"""Operations inside a remote OpenBot host container over the Dokploy API.

Dokploy's docker router has file endpoints and no exec endpoint, so commands
run through a disabled one-shot compose schedule triggered with
``schedule.runManually`` and write output to ``container_work_dir``.
"""

from __future__ import annotations

import base64
import posixpath
import shlex
import sys
import time
from typing import Any, Sequence

from openbot_skillkit import net


def helper_paths(work_dir: str) -> dict[str, str]:
    """Paths of the three short-lived helper files inside the container."""
    root = str(work_dir).rstrip("/") or "/"
    return {
        "run": posixpath.join(root, "hostctl-run"),
        "out": posixpath.join(root, "hostctl-out.txt"),
        "claim": posixpath.join(root, "hostctl-claim.txt"),
    }


def _containers(api: Any, app_name: str) -> list[dict[str, Any]]:
    """Containers reported for the stored compose appName."""
    if not app_name:
        return []
    return list(
        api.get(
            "docker.getContainersByAppNameMatch",
            appName=app_name,
            appType="docker-compose",
        )
        or []
    )


def list_containers(api: Any, app_name: str) -> list[dict[str, Any]]:
    """Every deduplicated container reported for the stored appName."""
    found: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for container in _containers(api, app_name):
        key = container.get("containerId") or container.get("name")
        if key is not None and key in seen:
            continue
        if key is not None:
            seen.add(key)
        found.append(container)
    return found


def find_container(api: Any, app_name: str) -> dict[str, Any] | None:
    """Find the app's container in one lookup by stored compose appName."""
    containers = _containers(api, app_name)
    if not containers:
        return None
    for container in containers:
        if container.get("state") == "running":
            return container
    return containers[0]


def write_file(api: Any, container_id: str, path: str, content: str) -> None:
    """Copy a file into the container (works on stopped containers too)."""
    api.post(
        "docker.writeContainerFile",
        {"containerId": container_id, "path": path, "content": content},
    )


def read_file(api: Any, container_id: str, path: str) -> str:
    """Read a file from a running container."""
    answer = api.get("docker.readContainerFile", containerId=container_id, path=path)
    return base64.b64decode(answer.get("content", "")).decode("utf-8", "replace")


def file_exists(api: Any, container_id: str, path: str) -> bool:
    try:
        read_file(api, container_id, path)
        return True
    except net.NetError:
        return False
    except Exception:
        return False


def _delete_file_with_error(api: Any, container_id: str, path: str) -> Exception | None:
    try:
        api.post(
            "docker.deleteContainerFile",
            {"containerId": container_id, "path": path},
        )
        return None
    except Exception as exc:
        return exc


def delete_file(api: Any, container_id: str, path: str) -> bool:
    """Delete a file inside a running container (best effort)."""
    return _delete_file_with_error(api, container_id, path) is None


def blank(api: Any, container_id: str, paths: Sequence[str]) -> list[tuple[str, str]]:
    """Remove helper files, or blank them if deletion fails.

    Never raises so ``finally`` cleanup cannot mask a primary error. Returns
    ``[(path, error), ...]`` for any path where both delete and blank failed.
    """
    failures: list[tuple[str, str]] = []
    for path in paths:
        delete_err = _delete_file_with_error(api, container_id, path)
        if delete_err is None:
            continue
        try:
            write_file(api, container_id, path, "")
            continue
        except Exception as write_err:
            detail = f"delete: {delete_err}; blank: {write_err}"
            failures.append((path, detail))
            print(f"warning: could not clear {path}: {detail}", file=sys.stderr)
    return failures


def blank_helpers(api: Any, container_id: str, work_dir: str) -> list[tuple[str, str]]:
    paths = helper_paths(work_dir)
    return blank(api, container_id, (paths["claim"], paths["run"], paths["out"]))


def _create_schedule(
    api: Any,
    compose_id: str,
    service_name: str,
    command: str,
    name: str,
) -> str:
    created = api.post(
        "schedule.create",
        {
            "name": name,
            "cronExpression": "0 0 1 1 *",
            "scheduleType": "compose",
            "composeId": compose_id,
            "serviceName": service_name,
            "shellType": "bash",
            "command": command,
            "enabled": False,
        },
    )
    return str(created["scheduleId"])


def exec_sync(
    api: Any,
    container_id: str,
    compose_id: str,
    service_name: str,
    command: str,
    out_path: str,
    timeout: float = 180,
    poll: float = 3,
) -> str:
    """Run one command inside the container and return its output."""
    name = f"hostctl-{int(time.time())}"
    delete_file(api, container_id, out_path)
    schedule_id = _create_schedule(api, compose_id, service_name, command, name)
    try:
        api.post("schedule.runManually", {"scheduleId": schedule_id})
        deadline = time.time() + timeout
        while time.time() < deadline:
            if file_exists(api, container_id, out_path):
                text = read_file(api, container_id, out_path)
                if "== done ==" in text:
                    return text
            time.sleep(poll)
        raise TimeoutError(f"command did not finish within {timeout}s")
    finally:
        api.post("schedule.delete", {"scheduleId": schedule_id})


def run_script(
    api: Any,
    container_id: str,
    compose_id: str,
    service_name: str,
    script: str,
    work_dir: str,
    args: Sequence[Any] = (),
    timeout: float = 180,
) -> str:
    """Copy a helper script into the container, run it with quoted args, return output."""
    if isinstance(args, (str, bytes)):
        raise TypeError("args must be a sequence of argument values, not a shell string")
    paths = helper_paths(work_dir)
    write_file(api, container_id, paths["run"], script)
    parts = [shlex.quote(paths["run"])] + [shlex.quote(str(value)) for value in args]
    command = (
        f"sh {' '.join(parts)} > {shlex.quote(paths['out'])} 2>&1; "
        f"echo '== done ==' >> {shlex.quote(paths['out'])}"
    )
    return exec_sync(
        api,
        container_id,
        compose_id,
        service_name,
        command,
        out_path=paths["out"],
        timeout=timeout,
    )
