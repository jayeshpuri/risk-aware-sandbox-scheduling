"""Run the Kumo simulator experiments and/or the real Docker benchmark."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

try:
    import docker  # type: ignore
except Exception:  # pragma: no cover
    docker = None

import summarize as summarizer
from logging_utils import logs_dir_for, setup_logging


CONFIG_FILES = {
    "e1": "e1_schedulers.cfg",
    "e2": "e2_attack_sweep.cfg",
    "e3": "e3_cluster_sweep.cfg",
    "e4": "e4_weight_sweep.cfg",
    "e5": "e5_sensitivity.cfg",
}

SCENARIO_FILES = {
    "e1": "e1.json",
    "e2": "e2.json",
}


def _replace_line(text: str, key: str, value: str) -> str:
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    if pattern.search(text):
        return pattern.sub(f"{key}={value}", text)
    return text.rstrip() + f"\n{key}={value}\n"


def _output_basename(text: str) -> str:
    match = re.search(r"^output_csv=(.+)$", text, re.MULTILINE)
    if not match:
        return "results.csv"
    return Path(match.group(1).strip()).name


def _apply_calibration(text: str, calibration: Dict[str, Any]) -> str:
    for level in ("container", "gvisor", "kata"):
        point = calibration.get(level)
        if not point:
            continue
        text = _replace_line(text, f"sandbox.{level}.cold",
                             str(round(point["cold_ms_median"], 3)))
        text = _replace_line(text, f"sandbox.{level}.warm",
                             str(round(point["warm_ms_median"], 3)))
    return text


def _apply_quick(text: str, name: str) -> str:
    if name == "e1":
        text = _replace_line(text, "sweep.seeds", "1,2")
    elif name == "e2":
        text = _replace_line(text, "sweep.seeds", "1,2")
        text = _replace_line(text, "sweep.attack_intensities", "0,1,5")
    return text


def _load_calibration(results_dir: Path) -> Dict[str, Any]:
    path = results_dir / "calibration.json"
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return raw
    return {p["level_name"]: p for p in raw}


def _prepare_config(name: str, configs_dir: Path, results_dir: Path,
                    output_prefix: str, calibration: Dict[str, Any],
                    quick: bool) -> Path:
    source = configs_dir / CONFIG_FILES[name]
    text = source.read_text(encoding="utf-8")
    basename = _output_basename(text)
    text = _replace_line(text, "output_csv", f"{output_prefix}/sim/{basename}")
    stem = Path(basename).stem
    text = _replace_line(text, "output_jsonl",
                         f"{output_prefix}/sim/{stem}.jsonl")
    if calibration:
        text = _apply_calibration(text, calibration)
    if quick:
        text = _apply_quick(text, name)
    out_dir = results_dir / "configs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{name}.cfg"
    out_path.write_text(text, encoding="utf-8")
    return out_path


def _clear_outputs(results_dir: Path, config: Path) -> None:
    text = config.read_text(encoding="utf-8")
    for key in ("output_csv", "output_jsonl"):
        match = re.search(rf"^{key}=(.+)$", text, re.MULTILINE)
        if not match:
            continue
        raw = match.group(1).strip()
        # Map container paths back to the results directory.
        if raw.startswith("/app/results/"):
            raw = raw[len("/app/results/"):]
        path = results_dir / raw
        if path.exists():
            path.unlink()


def _run_kumo_local(binary: Path, config: Path, log_path: Path,
                    logger: logging.Logger) -> None:
    try:
        proc = subprocess.run(
            [str(binary), str(config)],
            check=True,
            capture_output=True,
            text=True,
        )
        output = proc.stdout + proc.stderr
    except subprocess.CalledProcessError as exc:
        output = (exc.stdout or "") + (exc.stderr or "")
        log_path.write_text(output, encoding="utf-8")
        logger.error("kumo local failed rc=%s config=%s log=%s",
                     exc.returncode, config, log_path)
        raise
    log_path.write_text(output, encoding="utf-8")
    logger.info("kumo local finished config=%s log=%s bytes=%d",
                config, log_path, len(output))


def _host_results_path(client, container_path: Path) -> str:
    """Translate the bench container's results bind mount to the host path.

    Docker API calls use host paths, not paths inside the bench container.
    When the bench container runs with /results:/results, passing /results to
    the API would give the Kumo container an empty, unrelated volume.
    """
    override = os.getenv("KUMO_HOST_RESULTS_DIR")
    if override:
        return str(Path(override).expanduser().resolve())

    try:
        me = client.containers.get(socket.gethostname())
        for mount in me.attrs.get("Mounts", []):
            if mount.get("Destination") == str(container_path):
                source = mount.get("Source")
                if source:
                    return source
    except Exception:
        pass

    return str(container_path)


def _run_kumo_docker(image: str, config: Path, results_dir: Path,
                     log_path: Path, logger: logging.Logger) -> None:
    if docker is None:
        raise RuntimeError("The 'docker' Python package is required for sim mode")
    client = docker.from_env()
    try:
        client.images.get(image)
    except Exception as exc:
        logger.error("Kumo image '%s' not found: %s", image, exc)
        raise RuntimeError(
            f"Kumo image '{image}' not found. Build it with: make build"
        ) from exc
    # The config is under results/configs; results is mounted at /app/results.
    # The Docker API needs the host path, not /results from inside this
    # container, so resolve the bind mount from our own container metadata.
    host_results = _host_results_path(client, results_dir)
    logger.info("kumo docker results volume: container=%s host=%s",
                results_dir, host_results)
    container_cfg = f"/app/results/configs/{config.name}"
    output = client.containers.run(
        image,
        command=["./kumo_experiment", container_cfg],
        volumes={
            host_results: {"bind": "/app/results", "mode": "rw"},
        },
        working_dir="/app",
        remove=True,
    )
    text = output.decode(errors="replace") if output else ""
    log_path.write_text(text, encoding="utf-8")
    logger.info("kumo docker finished image=%s config=%s log=%s bytes=%d",
                image, config, log_path, len(text))
    if text:
        print(text[-2000:])


def run_sim(args, results_dir: Path, logs_dir: Path,
            logger: logging.Logger) -> List[Path]:
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    calibration = _load_calibration(results_dir)
    outputs: List[Path] = []
    sim_logs = logs_dir / "sim"
    sim_logs.mkdir(parents=True, exist_ok=True)
    for name in configs:
        if name not in CONFIG_FILES:
            raise SystemExit(f"unknown config: {name}")
        if args.kumo_bin:
            output_prefix = str(results_dir.resolve())
        else:
            output_prefix = "/app/results"
        config = _prepare_config(name, Path(args.configs_dir), results_dir,
                                 output_prefix, calibration, args.quick)
        _clear_outputs(results_dir, config)
        stamp = time.strftime("%Y%m%dT%H%M%S")
        log_path = sim_logs / f"{name}_{stamp}.log"
        logger.info("sim start name=%s config=%s log=%s calibration=%s "
                    "quick=%s", name, config, log_path,
                    bool(calibration), args.quick)
        if args.kumo_bin:
            _run_kumo_local(Path(args.kumo_bin), config, log_path, logger)
        else:
            _run_kumo_docker(args.kumo_image, config, results_dir, log_path,
                             logger)
        outputs.append(config)
    return outputs


def _real_output_path(prefix: str, name: str, policy: str, seed: int,
                      intensity: float) -> str:
    safe = policy.replace("/", "-")
    return f"{prefix}/real/{name}_{safe}_s{seed}_a{intensity}.jsonl"


def _load_scenario(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def run_real(args, results_dir: Path, logger: logging.Logger) -> Path:
    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    summary_path = results_dir / "real_summaries.jsonl"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    if summary_path.exists():
        summary_path.unlink()

    if args.real_prefix:
        output_prefix = args.real_prefix
    else:
        output_prefix = str(results_dir.resolve()) if args.local_mode else "/results"

    with summary_path.open("w", encoding="utf-8") as summary_fh:
        for name in scenarios:
            scenario = _load_scenario(Path(args.scenarios_dir) / SCENARIO_FILES[name])
            if args.quick:
                scenario["seeds"] = scenario.get("seeds", [1])[:2]
                scenario["attack_intensities"] = scenario.get(
                    "attack_intensities", [1])[:3]
                scenario["total_invocations"] = min(
                    scenario.get("total_invocations", 100), 40)
            for policy in scenario["policies"]:
                for seed in scenario["seeds"]:
                    for intensity in scenario["attack_intensities"]:
                        payload = dict(scenario)
                        payload.update({
                            "policy": policy,
                            "seed": seed,
                            "attack_per_victim": intensity,
                            "output": _real_output_path(
                                output_prefix, name, policy, seed, intensity),
                        })
                        payload.pop("policies", None)
                        payload.pop("seeds", None)
                        payload.pop("attack_intensities", None)
                        print(f"[real] {name} policy={policy} seed={seed} a={intensity}")
                        logger.info("real request scenario=%s policy=%s "
                                    "seed=%s attack=%s payload=%s",
                                    name, policy, seed, intensity,
                                    json.dumps(payload, sort_keys=True))
                        resp = requests.post(
                            f"{args.spawner_url}/v1/bench",
                            json=payload,
                            timeout=args.timeout,
                        )
                        logger.info("real response status=%s body=%s",
                                    resp.status_code, resp.text[:2000])
                        resp.raise_for_status()
                        data = resp.json()
                        data["scenario"] = name
                        data["attack_intensity"] = intensity
                        summary_fh.write(json.dumps(data) + "\n")
                        summary_fh.flush()
    return summary_path


def _summaries_to_csv(jsonl: Path, csv_path: Path) -> None:
    import pandas as pd
    if not jsonl.exists() or jsonl.stat().st_size == 0:
        return
    rows = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows:
        return
    pd.DataFrame(rows).to_csv(csv_path, index=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["sim", "real", "both"], default="both")
    parser.add_argument("--configs", default="e1,e2")
    parser.add_argument("--scenarios", default="e1,e2")
    parser.add_argument("--results-dir", default=os.getenv("KUMO_RESULTS_DIR", "/results"))
    parser.add_argument("--logs-dir", default=os.getenv("KUMO_LOGS_DIR", ""))
    parser.add_argument(
        "--configs-dir",
        default=os.getenv(
            "KUMO_CONFIGS_DIR",
            str(Path(__file__).resolve().parent.parent / "kumo" / "configs"),
        ),
    )
    parser.add_argument(
        "--scenarios-dir",
        default=os.getenv(
            "KUMO_SCENARIOS_DIR",
            str(Path(__file__).resolve().parent / "scenarios"),
        ),
    )
    parser.add_argument("--kumo-bin", default=os.getenv("KUMO_BIN", ""))
    parser.add_argument("--kumo-image", default=os.getenv("KUMO_IMAGE", "kumo-sim:latest"))
    parser.add_argument("--spawner-url", default=os.getenv("KUMO_SPAWNER_URL", "http://spawner:8080"))
    parser.add_argument("--real-prefix", default=os.getenv("KUMO_REAL_PREFIX", ""))
    parser.add_argument("--local-mode", action="store_true",
                        help="write real results to the host results dir")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--no-summarize", action="store_true")
    args = parser.parse_args()

    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = Path(args.logs_dir) if args.logs_dir else logs_dir_for(results_dir)
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = setup_logging("kumo.bench", logs_dir, "bench.log")
    logger.info("bench start mode=%s configs=%s scenarios=%s results=%s "
                "logs=%s quick=%s", args.mode, args.configs, args.scenarios,
                results_dir, logs_dir, args.quick)

    if args.mode in ("sim", "both"):
        if args.kumo_bin:
            args.local_mode = True
        run_sim(args, results_dir, logs_dir, logger)

    if args.mode in ("real", "both"):
        summary_jsonl = run_real(args, results_dir, logger)
        _summaries_to_csv(summary_jsonl, results_dir / "real_summaries.csv")

    if not args.no_summarize:
        written = summarizer.summarize(results_dir)
        logger.info("summarize written=%s", written)
        print(json.dumps(written, indent=2))
    logger.info("bench done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
