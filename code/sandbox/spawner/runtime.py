"""Docker runtime adapter for real function containers.

The default backend is Docker. gVisor and Kata are selected with the
`--runtime` flag. On a host without those runtimes the preflight check fails
loudly; the benchmark is intended for a Linux VM with real isolation.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

from config import Settings


logger = logging.getLogger("kumo.runtime")


class RuntimeUnavailable(RuntimeError):
    pass


@dataclass
class ContainerHandle:
    id: str
    name: str
    worker: int
    tenant: int
    function: str
    level: int
    runtime: str
    created_at: float
    last_used: float
    backend: str = "docker"


class DockerRuntime:
    def __init__(self, settings: Settings):
        self.settings = settings
        try:
            import docker  # type: ignore
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise RuntimeUnavailable(
                "The 'docker' Python package is not installed. "
                "Install spawner/requirements.txt."
            ) from exc
        try:
            self.client = docker.from_env()
            self.client.ping()
        except Exception as exc:  # pragma: no cover - environment dependent
            raise RuntimeUnavailable(
                f"Cannot connect to the Docker daemon: {exc}. "
                "Mount /var/run/docker.sock into the spawner container."
            ) from exc

    def runtime_names(self) -> Dict[str, Any]:
        info = self.client.info()
        return dict(info.get("Runtimes", {}))

    def image_exists(self, image: str) -> bool:
        try:
            self.client.images.get(image)
            return True
        except Exception:
            return False

    def preflight(self, image: Optional[str] = None) -> Dict[str, Any]:
        image = image or self.settings.image
        runtimes = self.runtime_names()
        result: Dict[str, Any] = {
            "runtimes": sorted(runtimes.keys()),
            "image": image,
            "levels": {},
        }

        if not self.image_exists(image):
            raise RuntimeUnavailable(
                f"Function image '{image}' is missing. "
                "Build it with: make images"
            )

        for level in (0, 1, 2):
            runtime = self.settings.runtime_for(level)
            name = self.settings.level_name(level)
            if level > 0 and runtime not in runtimes:
                raise RuntimeUnavailable(
                    f"Required Docker runtime '{runtime}' for {name} is not "
                    f"registered. Available: {sorted(runtimes.keys())}. "
                    "Install gVisor (runsc) and Kata, register them in "
                    "/etc/docker/daemon.json, and restart Docker."
                )
            try:
                self.client.containers.run(
                    image,
                    "true",
                    runtime=runtime,
                    remove=True,
                    network_disabled=True,
                    stdout=True,
                    stderr=True,
                )
                result["levels"][name] = {"runtime": runtime, "ok": True}
            except Exception as exc:
                raise RuntimeUnavailable(
                    f"Runtime '{runtime}' for {name} failed a smoke test: {exc}"
                ) from exc
        return result

    def create(self, worker: int, tenant: int, function: str, level: int,
               image: str, cpu_cores: float, memory_mb: int) -> ContainerHandle:
        runtime = self.settings.runtime_for(level)
        name = f"kumo-{uuid.uuid4().hex[:12]}"
        now = time.time()
        try:
            container = self.client.containers.create(
                image,
                command=["sleep", "infinity"],
                name=name,
                runtime=runtime,
                detach=True,
                network_disabled=True,
                nano_cpus=int(max(cpu_cores, 0.01) * 1e9),
                mem_limit=f"{max(memory_mb, 16)}m",
                labels={
                    "kumo.worker": str(worker),
                    "kumo.tenant": str(tenant),
                    "kumo.function": function,
                    "kumo.level": str(level),
                    "kumo.runtime": runtime,
                },
            )
            container.start()
        except Exception as exc:
            raise RuntimeUnavailable(
                f"Failed to start a {self.settings.level_name(level)} "
                f"container with runtime '{runtime}': {exc}"
            ) from exc
        logger.info("created container=%s worker=%d tenant=%d function=%s "
                    "level=%s runtime=%s", name, worker, tenant, function,
                    self.settings.level_name(level), runtime)
        return ContainerHandle(
            id=container.id,
            name=name,
            worker=worker,
            tenant=tenant,
            function=function,
            level=level,
            runtime=runtime,
            created_at=now,
            last_used=now,
        )

    def exec(self, handle: ContainerHandle, mode: str, service_ms: float) -> None:
        try:
            container = self.client.containers.get(handle.id)
            code, output = container.exec_run(
                ["python", "/fn.py", "--mode", mode, "--ms", str(service_ms)],
                demux=False,
            )
        except Exception as exc:
            raise RuntimeUnavailable(f"docker exec failed: {exc}") from exc
        if code != 0:
            text = output.decode(errors="replace") if isinstance(output, bytes) else str(output)
            logger.error("exec failed container=%s code=%s output=%s",
                         handle.name, code, text)
            raise RuntimeUnavailable(f"function exited with {code}: {text}")
        logger.debug("exec ok container=%s mode=%s service_ms=%.1f",
                     handle.name, mode, service_ms)

    def remove(self, handle: ContainerHandle) -> None:
        try:
            container = self.client.containers.get(handle.id)
            container.remove(force=True)
            logger.info("removed container=%s", handle.name)
        except Exception:
            pass

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass


class FakeRuntime:
    """Deterministic in-process runtime used by tests and dry runs."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def runtime_names(self) -> Dict[str, Any]:
        return {name: {} for name in self.settings.level_runtimes}

    def image_exists(self, image: str) -> bool:
        return True

    def preflight(self, image: Optional[str] = None) -> Dict[str, Any]:
        return {
            "runtimes": self.settings.level_runtimes,
            "image": image or self.settings.image,
            "levels": {
                self.settings.level_name(i): {
                    "runtime": self.settings.runtime_for(i),
                    "ok": True,
                }
                for i in (0, 1, 2)
            },
            "backend": "fake",
        }

    def create(self, worker: int, tenant: int, function: str, level: int,
               image: str, cpu_cores: float, memory_mb: int) -> ContainerHandle:
        time.sleep(0.001)
        now = time.time()
        return ContainerHandle(
            id=uuid.uuid4().hex,
            name=f"fake-{uuid.uuid4().hex[:8]}",
            worker=worker,
            tenant=tenant,
            function=function,
            level=level,
            runtime=self.settings.runtime_for(level),
            created_at=now,
            last_used=now,
            backend="fake",
        )

    def exec(self, handle: ContainerHandle, mode: str, service_ms: float) -> None:
        time.sleep(min(max(service_ms, 0.0) / 1000.0, 0.05))

    def remove(self, handle: ContainerHandle) -> None:
        pass

    def close(self) -> None:
        pass


def make_runtime(settings: Settings):
    if settings.backend == "fake":
        return FakeRuntime(settings)
    return DockerRuntime(settings)
