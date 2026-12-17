"""FastAPI entry point for the Kumo function spawner."""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from config import Settings
from logging_utils import log_dir, setup_jsonl_logger, setup_logging
from models import (
    BenchRequest,
    BenchSummary,
    CalibrateRequest,
    CalibrationPoint,
    FunctionSpec,
    InvocationResult,
    InvokeRequest,
)
from runtime import RuntimeUnavailable
from service import SaturatedError, SpawnerService, SpawnError


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger = setup_logging("kumo.spawner", "spawner.log")
    for child in ("kumo.service", "kumo.runtime", "kumo.policy"):
        child_logger = logging.getLogger(child)
        child_logger.setLevel(logging.INFO)
        child_logger.handlers = logger.handlers
        child_logger.propagate = False
    setup_jsonl_logger("kumo.invocations", "invocations.jsonl")
    setup_jsonl_logger("kumo.bench_summaries", "bench_summaries.jsonl")
    setup_jsonl_logger("kumo.calibration", "calibration.jsonl")

    settings = Settings()
    logger.info("starting spawner backend=%s image=%s workers=%d "
                "max_concurrency=%d runtimes=%s",
                settings.backend, settings.image, settings.num_workers,
                settings.max_concurrency, settings.level_runtimes)
    try:
        service = SpawnerService(settings)
    except RuntimeUnavailable as exc:
        logger.error("cannot create runtime: %s", exc)
        raise
    app.state.settings = settings
    app.state.service = service
    app.state.preflight_error = None

    if not _bool_env("KUMO_SKIP_PREFLIGHT", False):
        try:
            result = service.preflight()
            logger.info("preflight ok: %s", result)
        except RuntimeUnavailable as exc:
            app.state.preflight_error = str(exc)
            logger.error("preflight failed: %s", exc)
            if settings.require_runtimes:
                raise
    service.reload_calibration()
    logger.info("spawner ready")
    try:
        yield
    finally:
        logger.info("spawner shutting down")
        service.runtime.close()


app = FastAPI(
    title="Kumo Function Spawner",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    logger = logging.getLogger("kumo.spawner")
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("http %s %s failed after %.1fms",
                         request.method, request.url.path,
                         (time.perf_counter() - started) * 1000.0)
        raise
    logger.info("http %s %s -> %d %.1fms",
                request.method, request.url.path, response.status_code,
                (time.perf_counter() - started) * 1000.0)
    return response


def _service() -> SpawnerService:
    return app.state.service


def _settings() -> Settings:
    return app.state.settings


def _resolve_output(path: str | None) -> str | None:
    if not path:
        return path
    if os.path.isabs(path):
        return path
    return os.path.join(_settings().results_dir, path)


@app.get("/healthz")
def healthz() -> Dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> Dict[str, Any]:
    settings = _settings()
    error = getattr(app.state, "preflight_error", None)
    preflight = getattr(_service(), "_last_preflight", None)
    if error:
        raise HTTPException(status_code=503, detail=error)
    return {
        "status": "ready",
        "backend": settings.backend,
        "image": settings.image,
        "runtimes": preflight.get("runtimes") if preflight else None,
        "preflight": preflight,
    }


@app.post("/v1/preflight")
def run_preflight() -> Dict[str, Any]:
    try:
        result = _service().preflight()
        app.state.preflight_error = None
        return result
    except RuntimeUnavailable as exc:
        app.state.preflight_error = str(exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/v1/functions", response_model=List[FunctionSpec])
def list_functions() -> List[FunctionSpec]:
    return _service().list_functions()


@app.post("/v1/functions", response_model=FunctionSpec)
def register_function(spec: FunctionSpec) -> FunctionSpec:
    return _service().register_function(spec)


@app.post("/v1/invoke", response_model=List[InvocationResult])
def invoke(req: InvokeRequest) -> List[InvocationResult]:
    service = _service()
    results: List[InvocationResult] = []
    for _ in range(req.count):
        try:
            results.append(
                service.invoke(req.function_id, req.tenant, req.policy)
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SaturatedError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except SpawnError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    return results


@app.post("/v1/bench", response_model=BenchSummary)
def bench(req: BenchRequest) -> BenchSummary:
    req.output = _resolve_output(req.output)
    try:
        return _service().bench(req)
    except RuntimeUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (SaturatedError, SpawnError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/v1/calibrate", response_model=List[CalibrationPoint])
def calibrate(req: CalibrateRequest) -> List[CalibrationPoint]:
    req.output = _resolve_output(req.output)
    try:
        return _service().calibrate(req)
    except RuntimeUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (SaturatedError, SpawnError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/v1/metrics")
def metrics() -> Dict[str, Any]:
    return _service().metrics()


@app.get("/v1/workers")
def workers() -> List[Dict[str, Any]]:
    return _service().worker_snapshot()


@app.get("/v1/logs")
def list_logs() -> List[Dict[str, Any]]:
    root = os.path.abspath(log_dir())
    entries: List[Dict[str, Any]] = []
    if os.path.isdir(root):
        for dirpath, _, filenames in os.walk(root):
            for filename in filenames:
                path = os.path.join(dirpath, filename)
                entries.append({
                    "name": os.path.relpath(path, root),
                    "bytes": os.path.getsize(path),
                })
    return sorted(entries, key=lambda e: e["name"])


@app.get("/v1/logs/{name:path}", response_class=PlainTextResponse)
def read_log(name: str) -> str:
    root = os.path.abspath(log_dir())
    path = os.path.abspath(os.path.join(root, name))
    if not path.startswith(root + os.sep):
        raise HTTPException(status_code=400, detail="invalid log path")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="log not found")
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()
