"""Runs the load test scenarios against a platform of its own, and saves what was measured.

Usage: python loadtest/run.py "MacBook Pro"

The name of the machine goes into the report. The platform is started for the test and removed
afterwards. All scenarios together take about 20 minutes.
"""

import json
import os
import platform
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
FILES = ("compose.yml", "compose.dev.yml", "compose.load.yml")
COMPOSE = ["docker", "compose", *(part for file in FILES for part in ("-f", f"deploy/{file}"))]
PROJECT = "tomato-load"
# Nobody can reach this platform from outside, so its passwords protect nothing.
ENVIRONMENT = os.environ | {
    "POSTGRES_PASSWORD": "load",
    "AGENT_API_KEY": "tmt_load",
    "MCP_TOKEN": "load",
    "ENABLE_TEST_HOOKS": "true",
}
RESULTS = ROOT / "loadtest" / "results"

# Streams and seconds. The first requests of a new process are slow, and that never comes back.
WARM_UP = (20, 5)
SECONDS = 60
DIRECT_SECONDS = 15
STEP_SECONDS = 20
# When no new trace arrives for this long, the rest is lost.
QUIET_SECONDS = 20
STEPS = (200, 300, 400, 500, 600, 800, 1000, 1200, 1500, 2000)
# The climb ends when more than 1 of 100 requests fail, or when this many milliseconds are added to
# the first token of the slowest 5 of 100.
MAX_FAILED = 0.01
MAX_ADDED_MS = 1000
# So many requests at once that a worker never refuses one.
NO_LIMIT = {"MAX_REQUESTS_IN_FLIGHT": "100000"}
# With less than this, the embedding table is pushed out of memory and read from the disk again and
# again. The test would then measure the disk.
MIN_FREE_GB = 1.5
MEGABYTE = {"MiB": 1.048576, "GiB": 1073.741824, "KiB": 0.001024, "B": 0.000001}


def compose(*arguments: str, settings: dict[str, str] | None = None) -> str:
    """Run a compose command, and return what it prints."""
    done = subprocess.run(
        [*COMPOSE, *arguments],
        cwd=ROOT,
        env=ENVIRONMENT | (settings or {}),
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise RuntimeError(f"compose {' '.join(arguments)} failed:\n{done.stderr}")
    return done.stdout


class Usage:
    """Watches how much processor time and memory every service uses."""

    def __init__(self) -> None:
        """Start watching. Docker gives a new line for every container each second."""
        self._cpu: dict[str, list[float]] = {}
        self._memory: dict[str, list[float]] = {}
        names = compose("ps", "--format", "{{.Name}}").split()
        self._docker = subprocess.Popen(
            ["docker", "stats", "--format", "json", *names], stdout=subprocess.PIPE, text=True
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        """Add up the instances of a service, such as the four mock providers."""
        for line in self._docker.stdout:
            # The lines are made for a terminal, so they begin with codes that move the cursor.
            data = json.loads(line[line.index("{") : line.rindex("}") + 1]) if "{" in line else {}
            if "%" not in data.get("CPUPerc", ""):
                continue
            service = data["Name"].removeprefix(f"{PROJECT}-").rsplit("-", 1)[0]
            number, unit = split_unit(data["MemUsage"].split(" / ")[0])
            self._cpu.setdefault(service, []).append(float(data["CPUPerc"].rstrip("%")))
            self._memory.setdefault(service, []).append(number * MEGABYTE[unit])

    def stop(self) -> dict[str, dict[str, float]]:
        """The average and the highest value of one instance of every service."""
        self._docker.terminate()
        return {
            service: {
                "cpu_percent": round(sum(values) / len(values), 1),
                "cpu_percent_max": round(max(values), 1),
                "memory_mb": round(max(self._memory[service])),
            }
            for service, values in sorted(self._cpu.items())
            if service != "load"
        }


def split_unit(text: str) -> tuple[float, str]:
    """The number and the unit in a text such as 1.4GiB."""
    unit = text.lstrip("0123456789.")
    return float(text.removesuffix(unit)), unit


def measure(
    streams: int, seconds: int, *options: str, at_half: Callable[[], object] | None = None
) -> dict[str, Any]:
    """Run the client once, and do something when half of the time is over."""
    command = [*COMPOSE, "run", "--rm", "--no-deps", "load"]
    command += ["--streams", str(streams), "--seconds", str(seconds), *options]
    usage = Usage()
    client = subprocess.Popen(
        command,
        cwd=ROOT,
        env=ENVIRONMENT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    last = ""
    for line in client.stdout:
        last = line
        if line.strip() == "half" and at_half:
            at_half()
    if client.wait():
        raise RuntimeError(f"the client failed:\n{client.stderr.read()}")
    return json.loads(last) | {"usage": usage.stop()}


def compare(
    streams: int, seconds: int, *options: str, at_half: Callable[[], object] | None = None
) -> dict[str, Any]:
    """The same load without and with the gateway."""
    direct = measure(streams, DIRECT_SECONDS, "--direct")
    result = {"direct": direct, "gateway": measure(streams, seconds, *options, at_half=at_half)}
    show(f"{streams} streams", result)
    return result


def added(result: dict[str, Any], part: str = "steady") -> dict[str, float]:
    """What the gateway adds to the time until the first token."""
    through = result["gateway"][part]["first_token_ms"]
    # Nothing breaks at half time of the direct run, so both halves are compared with all of it.
    direct = result["direct"]["burst" if part == "burst" else "steady"]["first_token_ms"]
    return {name: round(through[name] - direct[name], 1) for name in through}


def show(name: str, result: dict[str, Any]) -> None:
    """One line for the person who waits."""
    steady = result["gateway"]["steady"]
    failed = f"{steady['failed']} of {steady['requests']} failed"
    print(f"{name}: added to the first token {added(result)} ms, {failed}", flush=True)


def climb(streams_from: int = 0) -> list[dict[str, Any]]:
    """More and more streams, until something gives way."""
    steps = []
    for streams in STEPS:
        if streams < streams_from:
            continue
        steps.append(compare(streams, STEP_SECONDS))
        steady = steps[-1]["gateway"]["steady"]
        if steady["failed"] > MAX_FAILED * steady["requests"]:
            break
        if added(steps[-1])["p95"] > MAX_ADDED_MS:
            break
    return steps


def climb_without_limit(streams_from: int) -> list[dict[str, Any]]:
    """Go on where the gateway began to refuse requests, to see what the refusal protects from."""
    restart_gateway(NO_LIMIT)
    steps = climb(streams_from)
    restart_gateway({})
    return steps


def restart_gateway(settings: dict[str, str]) -> None:
    """Give the gateway other settings, and warm it up again."""
    compose("up", "--detach", "--wait", "gateway", settings=settings)
    measure(*WARM_UP)


def count_traces() -> int:
    """The traces that are in the database."""
    query = "SELECT count(*) FROM traces"
    return int(compose("exec", "-T", "postgres", "psql", "-U", "tomato", "-tAc", query))


def without_postgres(streams: int) -> dict[str, Any]:
    """Stop the database at half time, and look whether its traces arrive later."""
    before = wait_for_traces()
    result = compare(streams, SECONDS, at_half=lambda: compose("kill", "postgres"))
    compose("start", "postgres")
    started = time.monotonic()
    # The client sends one request before each run, to see which provider answers.
    sent = 2 + sum(result["gateway"][part]["requests"] for part in ("burst", "steady"))
    saved = wait_for_traces(before + sent) - before
    seconds = round(time.monotonic() - started)
    return result | {"traces": {"sent": sent, "saved": saved, "seconds_until_saved": seconds}}


def wait_for_traces(expected: int | None = None) -> int:
    """Count the traces when all expected ones have arrived, or when no more arrive."""
    count, changed = -1, time.monotonic()
    while count != expected and time.monotonic() - changed < QUIET_SECONDS:
        time.sleep(1)
        try:
            now = count_traces()
        except RuntimeError:
            # The database is still starting.
            continue
        if now != count:
            count, changed = now, time.monotonic()
    return count


def describe_machine(name: str) -> dict[str, Any]:
    """What the numbers depend on."""
    info = json.loads(subprocess.check_output(["docker", "info", "--format", "json"]))
    if platform.system() == "Darwin":
        cpu = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True)
    else:
        lines = Path("/proc/cpuinfo").read_text().splitlines()
        cpu = next(line.split(":")[1] for line in lines if line.startswith("model name"))
    commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True)
    return {
        "machine": name,
        "cpu": cpu.strip(),
        "cores": info["NCPU"],
        "memory_gb": round(info["MemTotal"] / 1e9, 1),
        "system": info["OperatingSystem"],
        "date": datetime.now().astimezone().isoformat(timespec="minutes"),
        "commit": commit.strip(),
        "gateway_workers": int(ENVIRONMENT.get("GATEWAY_WORKERS", 2)),
    }


def free_memory_gb() -> float:
    """What the running platform has left. On a Mac this is the memory of the machine for Docker."""
    line = compose("exec", "-T", "redis", "grep", "MemAvailable", "/proc/meminfo")
    free = round(int(line.split()[1]) * 1024 / 1e9, 1)
    if free < MIN_FREE_GB:
        raise RuntimeError(f"Only {free} GB of memory are free. Stop other containers first.")
    return free


def main() -> None:
    """Start the platform, run every scenario, save the results and remove the platform."""
    results = describe_machine(sys.argv[1])
    compose("up", "--build", "--detach", "--wait")
    try:
        measure(*WARM_UP)
        results["free_memory_gb"] = free_memory_gb()
        results["streams_50"] = compare(50, SECONDS)
        results["streams_100"] = compare(100, SECONDS)
        results["postgres_stops"] = without_postgres(50)
        results["climb"] = climb()
        last = results["climb"][-1]["gateway"]
        if "overloaded" in last["steady"]["errors"]:
            results["climb_without_limit"] = climb_without_limit(last["streams"])
        # The last one, because it leaves an open breaker behind.
        results["provider_dies"] = compare(50, SECONDS, "--fail-at-half")
    finally:
        compose("down", "--volumes")
    RESULTS.mkdir(exist_ok=True)
    name = "-".join([results["date"][:10], *results["machine"].lower().split()])
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(results, indent=1) + "\n")
    print(f"Saved in {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
