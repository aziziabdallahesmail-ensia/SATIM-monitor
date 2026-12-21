#!/usr/bin/env python3
"""Launch a disposable, command-line controlled replay. Requires Python 3.12 and Docker Compose."""

import argparse
import functools
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend/src"))
from technocraft_backend.simulation_input import load_input, validate_delays  # noqa: E402

RUNTIME = ROOT / ".runtime/simulations"


def private_write(path, content):
    descriptor = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write(content)


def docker_env():
    # Deliberately exclude DATABASE_URL, COMPOSE_*, SMTP_*, API_TOKEN, and .env values.
    names = (
        "PATH",
        "HOME",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "XDG_RUNTIME_DIR",
        "SSH_AUTH_SOCK",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
    )
    return {name: os.environ[name] for name in names if name in os.environ}


@functools.cache
def compose_command():
    """The Compose CLI available here: the `docker compose` plugin, else standalone
    `docker-compose` (both accept the same arguments)."""
    for candidate in (["docker", "compose"], ["docker-compose"]):
        try:
            subprocess.run(
                [*candidate, "version"],
                env=docker_env(),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
            return candidate
        except (OSError, subprocess.SubprocessError):
            continue
    raise RuntimeError("Docker Compose is not installed (`docker compose` or `docker-compose`)")


def compose(directory, project):
    return [
        *compose_command(),
        "--project-directory",
        str(ROOT),
        "--env-file",
        str(directory / "session.env"),
        "-p",
        project,
        "-f",
        str(directory / "compose.yaml"),
    ]


def cleanup(run_id):
    if not re.fullmatch(r"sim_[a-f0-9]{12}", run_id):
        raise ValueError("Invalid simulation run ID")
    directory = RUNTIME / run_id
    if not directory.exists():
        print("Session metadata already removed; nothing to clean.")
        return
    manifest = json.loads((directory / "manifest.json").read_text())
    project = f"technocraft-{run_id.replace('_', '-')}"
    if manifest != {"run_id": run_id, "project": project} or directory.is_symlink():
        raise ValueError("Recovery manifest does not identify this simulation")
    with (directory / "cleanup.log").open("a") as log:
        subprocess.run(
            [
                *compose(directory, project),
                "down",
                "--volumes",
                "--remove-orphans",
                "--timeout",
                "30",
            ],
            env=docker_env(),
            stdout=log,
            stderr=log,
            check=True,
            timeout=180,
        )
    for kind, command in (
        ("containers", ["ps", "-aq"]),
        ("volumes", ["volume", "ls", "-q"]),
        ("networks", ["network", "ls", "-q"]),
    ):
        remaining = subprocess.check_output(
            ["docker", *command, "--filter", f"label=com.docker.compose.project={project}"],
            env=docker_env(),
            text=True,
            timeout=15,
        ).strip()
        if remaining:
            raise RuntimeError(f"Simulation {kind} remain; retry cleanup")
    # Remove only the private per-session tags; shared base images/build cache are retained.
    subprocess.run(
        [
            "docker",
            "image",
            "rm",
            f"technocraft-simulation-backend:{run_id}",
            f"technocraft-simulation-profiling:{run_id}",
            f"technocraft-simulation-frontend:{run_id}",  # Cleanup for older manifests.
        ],
        env=docker_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    shutil.rmtree(directory)
    print("Removed simulation containers, network, volumes, and credentials.")


def request(base, token, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + "/" + path,
        data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    # Local session credentials must never travel through a shell-configured proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "data/X_test_transactions.csv")
    parser.add_argument("--min-delay", type=float, default=0.01)
    parser.add_argument("--max-delay", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--days", type=int)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--auto-start", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--console-url", default="http://127.0.0.1:8080")
    parser.add_argument("--auto-close", action="store_true")
    parser.add_argument("--startup-timeout", type=int, default=300)
    parser.add_argument("--initial-timeout", type=int, default=600)
    parser.add_argument("--barrier-timeout", type=int, default=300)
    parser.add_argument("--model-timeout", type=int, default=900)
    parser.add_argument("--cleanup")
    args = parser.parse_args()
    if args.cleanup:
        cleanup(args.cleanup)
        return 0
    validate_delays(args.min_delay, args.max_delay)
    console = args.console_url.rstrip("/")
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):[0-9]{1,5}", console):
        raise ValueError("Console URL must be a local HTTP origin with an explicit port")
    if (
        not 0 <= args.port <= 65535
        or min(args.startup_timeout, args.initial_timeout, args.barrier_timeout, args.model_timeout)
        < 1
    ):
        raise ValueError("Invalid port or timeout")
    rows, checksum = load_input(args.input, args.days)
    compose_command()
    subprocess.run(
        ["docker", "info"],
        env=docker_env(),
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    )
    run_id = "sim_" + secrets.token_hex(6)
    project = f"technocraft-{run_id.replace('_', '-')}"
    directory = RUNTIME / run_id
    directory.mkdir(parents=True, mode=0o700)
    directory.chmod(0o700)
    token, password = secrets.token_hex(32), secrets.token_hex(24)
    private_write(directory / "manifest.json", json.dumps({"run_id": run_id, "project": project}))
    private_write(directory / "compose.yaml", (ROOT / "compose.simulation.yaml").read_text())
    private_write(directory / "operator-token", token + "\n")
    shutil.copyfile(args.input, directory / "input.csv")
    (directory / "input.csv").chmod(0o600)
    (directory / "artifacts").mkdir(mode=0o700)
    selection = ROOT / "backend/artifacts/model_selection.json"
    if selection.exists():
        private_write(directory / "artifacts/model_selection.json", selection.read_text())
    config = {
        "input": "/session/input.csv",
        "days": args.days,
        "checksum": checksum,
        "min_delay": args.min_delay,
        "max_delay": args.max_delay,
        "seed": args.seed,
        "total": len(rows),
        "first_day": str(rows[0]["stamp"].date()),
        "last_day": str(rows[-1]["stamp"].date()),
        "initial_timeout": args.initial_timeout,
        "barrier_timeout": args.barrier_timeout,
        "model_timeout": args.model_timeout,
    }
    private_write(directory / "config.json", json.dumps(config))
    private_write(
        directory / "session.env",
        f"SIMULATION_ID={run_id}\n"
        f"SIMULATION_PASSWORD={password}\nSIMULATION_TOKEN={token}\n"
        f"SIMULATION_DIRECTORY={directory}\nSIMULATION_PORT={args.port}\n"
        f"SIMULATION_CONSOLE_ORIGIN={console}\n",
    )
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stop)
    command = compose(directory, project)
    failure = False
    process = None
    try:
        print(
            f"Preparing {run_id}: {len(rows):,} transactions; "
            f"{config['first_day']} to {config['last_day']}."
        )
        print(f"Build/startup log: {directory / 'startup.log'}", flush=True)
        with (directory / "startup.log").open("w") as log:
            process = subprocess.Popen(
                [*command, "build", "runner", "profiling"], env=docker_env(), stdout=log, stderr=log
            )
            last = 0
            while process.poll() is None:
                if stopping:
                    raise InterruptedError
                if time.monotonic() - last > 30:
                    print("Building simulation images…", flush=True)
                    last = time.monotonic()
                time.sleep(0.2)
            if process.returncode:
                raise RuntimeError("ImageBuildFailed")
            process = subprocess.Popen(
                [*command, "up", "-d", "--wait", "--wait-timeout", str(args.startup_timeout)],
                env=docker_env(),
                stdout=log,
                stderr=log,
            )
            deadline = time.monotonic() + args.startup_timeout + 30
            while process.poll() is None:
                if stopping:
                    raise InterruptedError
                if time.monotonic() > deadline:
                    raise TimeoutError("ServiceStartupTimeout")
                time.sleep(0.2)
            if process.returncode:
                raise RuntimeError("ServiceStartupFailed")
        port = (
            subprocess.check_output(
                [*command, "port", "backend", "8000"], env=docker_env(), text=True, timeout=15
            )
            .strip()
            .rsplit(":", 1)[1]
        )
        base = f"http://127.0.0.1:{port}"
        print(
            f"Open the main dashboard: {console}/?replay={run_id}.{port}\nLogin token file: {directory / 'operator-token'}",
            flush=True,
        )
        print("Replay starts when ready. Ctrl+C removes its temporary data.", flush=True)
        previous = None
        ready_deadline = time.monotonic() + args.initial_timeout + 30
        last_ok = time.monotonic()
        while not stopping:
            try:
                state = request(base, token, "simulation/status")
                last_ok = time.monotonic()
            except (OSError, ValueError):
                if time.monotonic() - last_ok > 30:
                    raise RuntimeError("SimulationAPIUnavailable") from None
                time.sleep(1)
                continue
            phase = state["phase"]
            if state.get("heartbeat_age_seconds", 0) > 30:
                raise RuntimeError("SimulationRunnerHeartbeatExpired")
            if state["requested"] == "end":
                break
            if phase == "initializing" and time.monotonic() > ready_deadline:
                raise TimeoutError("TrainingInitializationTimeout")
            if phase == "ready" and state["requested"] != "start":
                request(base, token, "simulation/control", {"action": "start"})
            summary = (phase, state["cursor"], state["completed_through"])
            if summary != previous:
                print(
                    f"{phase}: {state['cursor']}/{len(rows)} inserted; "
                    f"scored through {state['completed_through'] or '—'}",
                    flush=True,
                )
                previous = summary
                if phase == "failed":
                    print(f"Failure code: {state['error_code']}", file=sys.stderr)
            if phase in ("completed", "stopped", "failed") and args.auto_close:
                failure = phase == "failed"
                break
            if phase == "failed" and state["started_at"] is None:
                raise RuntimeError("TrainingInitializationFailed")
            time.sleep(1)
    except InterruptedError:
        pass
    except Exception as exc:
        failure = True
        code = str(exc) if isinstance(exc, (RuntimeError, TimeoutError)) else type(exc).__name__
        print(f"Simulation failed ({code}); removing its temporary resources.", file=sys.stderr)
    finally:
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        try:
            cleanup(run_id)
        except Exception:
            failure = True
            print(
                f"Cleanup incomplete. Recover with: python backend/scripts/simulate_stream.py "
                f"--cleanup {run_id}",
                file=sys.stderr,
            )
    return int(failure)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(
            f"Cannot launch simulation ({type(exc).__name__}). Check Docker, inputs and options.",
            file=sys.stderr,
        )
        sys.exit(1)
