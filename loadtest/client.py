"""Keeps a number of streams open against the gateway or the mock provider, and measures them.

It runs in a container beside the gateway. `run.py` starts it and reads the JSON it prints last.
"""

import argparse
import asyncio
import json
import multiprocessing
import random
import re
import socket
import time
import urllib.request
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from typing import Any

import aiohttp

GATEWAY = "http://caddy/v1/chat/completions"
CONTROL = "http://control:8000/api/eval/team"
MOCK = "http://mockllm:8000"
PROVIDERS = ("openai", "anthropic", "gemini", "groq")

# How the mock providers act: 50 chunks a second is a usual speed of a small model.
BEHAVIOUR = {"first_token_ms": 300, "chunk_ms": 20, "answer_words": 80}
TEAMS = 10
LIMITS = {"rpm": 1_000_000, "budget_inr": 10_000_000}
STREAMS_PER_PROCESS = 100
# After the first answer, every stream waits up to this long once. Otherwise they would all start
# together again and again, because all answers take equally long.
SPREAD_SECONDS = 2
TIMEOUT_SECONDS = 60
# The pause that the gateway asks for when it refuses a request.
RETRY_SECONDS = 1
# One message in this many holds a phone number.
PRIVATE_EVERY = 10

WORDS = (
    "order biryani late refund cold missing paneer rider address coupon payment failed chicken "
    "extra spicy restaurant closed app update delivery hour minute curry rice bread dessert drink "
    "ka ki mera nahi aaya kab milega khana thanda galat paisa wapas kripya jaldi bhejo dobara"
).split()
SYSTEM = {"role": "system", "content": "You help the customers of a food delivery service."}

Sample = dict[str, Any]


def question() -> str:
    """A message that was never sent before, so that no answer comes from the cache."""
    text = " ".join(random.choices(WORDS, k=random.randint(15, 60)))
    if random.randrange(PRIVATE_EVERY) == 0:
        text += f" call 98{random.randrange(10**8):08d}"
    return f"{text} order TOM-{random.randrange(10**9)}"


async def send(session: aiohttp.ClientSession, url: str, key: str) -> Sample:
    """One streamed request. The time to the first token ends with the first part of the answer."""
    body = {"model": "auto", "stream": True, "messages": [SYSTEM, {"role": "user"}]}
    body["messages"][1]["content"] = question()
    sample: Sample = {"at": time.time(), "ok": False, "error": None}
    started = time.perf_counter()
    try:
        headers = {"authorization": f"Bearer {key}"}
        async with session.post(url, json=body, headers=headers) as response:
            tail = b""
            async for part in response.content.iter_any():
                if "first_ms" not in sample and b'"content"' in part:
                    sample["first_ms"] = (time.perf_counter() - started) * 1000
                tail = (tail + part)[-200:]
            sample["total_ms"] = (time.perf_counter() - started) * 1000
            sample["ok"] = response.status == 200 and b"[DONE]" in tail and b'"error"' not in tail
            if not sample["ok"]:
                code = re.search(rb'"code":\s*"(\w+)"', tail)
                sample["error"] = code[1].decode() if code else f"status {response.status}"
            sample["fallback"] = response.headers.get("x-tomato-fallback") == "true"
            sample["cache"] = response.headers.get("x-tomato-cache")
            if overhead := response.headers.get("x-tomato-overhead-ms"):
                sample["overhead_ms"] = float(overhead)
    except (aiohttp.ClientError, TimeoutError) as error:
        sample["error"] = type(error).__name__
    return sample


async def keep_open(
    session: aiohttp.ClientSession, url: str, key: str, until: float
) -> list[Sample]:
    """One stream after the other until the time is over. The first one belongs to the burst."""
    samples = [await send(session, url, key) | {"burst": True}]
    await asyncio.sleep(random.uniform(0, SPREAD_SECONDS))
    while time.time() < until:
        samples.append(await send(session, url, key) | {"burst": False})
        if not samples[-1]["ok"]:
            await asyncio.sleep(RETRY_SECONDS)
    return samples


async def measure_delay(delays: list[float]) -> None:
    """How late this process wakes up. If that is long, it measures itself and not the gateway."""
    while True:
        started = time.perf_counter()
        await asyncio.sleep(0.01)
        delays.append((time.perf_counter() - started - 0.01) * 1000)


async def run_streams(
    url: str, keys: list[str], streams: int, start: float, seconds: float
) -> tuple[list[Sample], list[float]]:
    """The part of one process. All processes begin at the same moment."""
    delays: list[float] = []
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
    connector = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        measuring = asyncio.create_task(measure_delay(delays))
        await asyncio.sleep(max(0, start - time.time()))
        results = await asyncio.gather(
            *(
                keep_open(session, url, keys[number % len(keys)], start + seconds)
                for number in range(streams)
            )
        )
        measuring.cancel()
    return [sample for samples in results for sample in samples], delays


def work(url: str, keys: list[str], streams: int, start: float, seconds: float) -> Any:  # noqa: ANN401
    """The start of a process."""
    return asyncio.run(run_streams(url, keys, streams, start, seconds))


def post(url: str, body: dict[str, Any]) -> dict[str, Any]:
    """A small request for the preparation."""
    data = json.dumps(body).encode()
    request = urllib.request.Request(url, data, {"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def set_mocks(provider: str, **behaviour: object) -> None:
    """Change how one provider acts, in every instance of the mock service."""
    addresses = {info[4][0] for info in socket.getaddrinfo("mockllm", 8000, socket.AF_INET)}
    for address in addresses:
        url = f"http://{address}:8000/mock/behaviour"
        post(url, BEHAVIOUR | {"provider": provider} | behaviour)


def first_choice(key: str) -> str:
    """The provider that the requests go to while everything works."""
    body = {"model": "auto", "messages": [{"role": "user", "content": question()}]}
    headers = {"authorization": f"Bearer {key}", "content-type": "application/json"}
    request = urllib.request.Request(GATEWAY, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.headers["x-tomato-provider"]


def percentiles(values: Iterable[float]) -> dict[str, float] | None:
    """The middle, and what the slowest 5 and 1 of 100 had to wait at least."""
    ordered = sorted(values)
    if not ordered:
        return None
    last = len(ordered) - 1
    return {f"p{share}": round(ordered[round(last * share / 100)], 1) for share in (50, 95, 99)}


def summarize(samples: list[Sample]) -> dict[str, Any]:
    """The numbers for one part of a run."""
    good = [sample for sample in samples if sample["ok"]]
    errors: dict[str, int] = {}
    for sample in samples:
        if not sample["ok"]:
            errors[sample["error"]] = errors.get(sample["error"], 0) + 1
    return {
        "requests": len(samples),
        "failed": len(samples) - len(good),
        "errors": errors,
        "fallbacks": sum(sample["fallback"] for sample in good),
        "cache_searches": sum(sample["cache"] in ("hit", "miss") for sample in good),
        "cache_hits": sum(sample["cache"] == "hit" for sample in good),
        "first_token_ms": percentiles(sample["first_ms"] for sample in good),
        "total_ms": percentiles(sample["total_ms"] for sample in good),
        "gateway_overhead_ms": percentiles(s["overhead_ms"] for s in good if "overhead_ms" in s),
    }


def main() -> None:
    """Prepare, run all processes, and print a summary for every part."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--streams", type=int, required=True)
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--direct", action="store_true", help="call the mock without the gateway")
    parser.add_argument("--fail-at-half", action="store_true", help="the first provider dies")
    options = parser.parse_args()
    for provider in PROVIDERS:
        set_mocks(provider)
    keys = [post(CONTROL, LIMITS)["api_key"] for _ in range(TEAMS)]
    dying = first_choice(keys[0])
    url = f"{MOCK}/openai/chat/completions" if options.direct else GATEWAY

    processes = -(-options.streams // STREAMS_PER_PROCESS)
    shares = [
        options.streams // processes + (n < options.streams % processes) for n in range(processes)
    ]
    start = time.time() + 2
    half = start + options.seconds / 2
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(processes, mp_context=context) as pool:
        running = [pool.submit(work, url, keys, n, start, options.seconds) for n in shares]
        time.sleep(max(0, half - time.time()))
        # `run.py` waits for this line.
        print("half", flush=True)
        if options.fail_at_half:
            set_mocks(dying, fail_status=503)
        results = [future.result() for future in running]
    samples = [sample for part, _ in results for sample in part]
    steady = [sample for sample in samples if not sample["burst"]]
    summary = {
        "streams": options.streams,
        "seconds": options.seconds,
        "processes": processes,
        "first_provider": dying,
        "requests_per_second": round(len(samples) / (max(s["at"] for s in samples) - start), 1),
        "client_delay_ms": percentiles(delay for _, delays in results for delay in delays),
        "burst": summarize([sample for sample in samples if sample["burst"]]),
        "steady": summarize(steady),
        "first_half": summarize([sample for sample in steady if sample["at"] < half]),
        "second_half": summarize([sample for sample in steady if sample["at"] >= half]),
    }
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
