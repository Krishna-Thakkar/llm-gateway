"""Writes `docs/LOAD_TEST.md` and the summary in the README from the results in `loadtest/results/`.

Usage: python loadtest/report.py
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from run import added

ROOT = Path(__file__).parent.parent
REPORT = ROOT / "docs" / "LOAD_TEST.md"
README = ROOT / "README.md"
BEGIN, END = "<!-- load test: begin -->\n", "<!-- load test: end -->\n"
PARTS = {"burst": "First burst", "steady": "Steady"}
HALVES = {"first_half": "Before", "second_half": "After"}

Result = dict[str, Any]

INTRODUCTION = """# Load test

This file is written by `loadtest/report.py`. All numbers were measured by `loadtest/run.py`.

**How it works.** A client keeps a number of streams open. When one ends, the next one begins. The
mock provider needs 300 ms until the first token and then sends 80 words, one every 20 ms, so an
answer takes about 2 seconds. Limits, budgets, the search for personal data, the cache search and
tracing are all on. Every prompt is new, so no answer comes from the cache. One in ten prompts holds
a phone number.

**What is measured.** The client measures the time until the first token twice: through the gateway,
and directly from the mock provider. The difference is what the gateway adds, including the network
and the reverse proxy. It is a difference of two percentiles, so p99 can be smaller than p95 when
the direct run had a slow request too. The gateway also measures its own part, which is the column
"Own number".

**First burst and steady state.** All streams begin at the same moment, which is the first burst.
After that they are spread over 2 seconds, like real traffic.

Client, gateway, Redis, Postgres and the mock providers all run on the same machine and share its
processor.
"""


def table(head: list[str], rows: list[list[object]]) -> str:
    """A table in Markdown. The first column is text, and the others are numbers."""
    lines = [head, ["---", *("---:" for _ in head[1:])], *rows]
    return "\n".join(f"| {' | '.join(map(str, line))} |" for line in lines) + "\n"


def three(values: dict[str, float] | None) -> str:
    """Three percentiles in one cell."""
    return " / ".join(f"{value:g}" for value in values.values()) if values else "–"


def failures(part: Result) -> str:
    """How many requests failed, and why."""
    reasons = ", ".join(f"{code} {count}" for code, count in part["errors"].items())
    return f"{part['failed']} of {part['requests']}" + (f" ({reasons})" if reasons else "")


def overhead_table(results: list[Result]) -> str:
    """What the gateway adds, for every number of streams."""
    head = ["Streams", "Phase", "Direct", "Through the gateway", "Added", "Own number", "Failed"]
    rows = []
    for result in results:
        for part, name in PARTS.items():
            through = result["gateway"][part]
            rows.append(
                [
                    result["gateway"]["streams"],
                    name,
                    three(result["direct"][part]["first_token_ms"]),
                    three(through["first_token_ms"]),
                    three(added(result, part)),
                    three(through["gateway_overhead_ms"]),
                    failures(through),
                ]
            )
    return "Milliseconds until the first token, as p50 / p95 / p99.\n\n" + table(head, rows)


def usage_table(results: list[Result]) -> str:
    """Processor and memory of the services."""
    head = ["Streams", "Requests per second"]
    services = ["gateway", "caddy", "redis", "postgres", "trace-worker", "mockllm"]
    rows = []
    for result in results:
        run = result["gateway"]
        cells = [
            f"{run['usage'][service]['cpu_percent']:g}% / {run['usage'][service]['memory_mb']} MB"
            for service in services
        ]
        delay = run["client_delay_ms"]["p95"]
        rows.append([run["streams"], run["requests_per_second"], *cells, f"{delay:g} ms"])
    names = [name.replace("-", " ").capitalize() for name in services]
    return (
        "Average processor time, where 100% is one core, and the most memory. "
        "The mock provider runs four times, and the numbers are those of one.\n\n"
        + table([*head, *names, "Client late, p95"], rows)
    )


def halves_table(result: Result) -> str:
    """Before and after something broke."""
    head = ["Half", "Requests", "Failed", "Answered by another model", "First token", "Added"]
    rows = []
    for half, name in HALVES.items():
        part = result["gateway"][half]
        cells = [part["requests"], part["failed"], part["fallbacks"]]
        rows.append([name, *cells, three(part["first_token_ms"]), three(added(result, half))])
    return "Milliseconds as p50 / p95 / p99.\n\n" + table(head, rows)


def verdict(value: float, limit: float) -> str:
    """Whether a target was met."""
    return f"{value:g} ms, {'met' if value < limit else 'missed'}"


def targets_table(results: Result) -> str:
    """The questions that the test was written for."""
    fifty, hundred = results["streams_50"], results["streams_100"]
    own = "gateway_overhead_ms"
    rows = [
        [
            "50 streams, p95 below 50 ms",
            verdict(added(fifty)["p95"], 50),
            verdict(fifty["gateway"]["steady"][own]["p95"], 50),
        ],
        [
            "100 streams, p99 below 50 ms",
            verdict(added(hundred)["p99"], 50),
            verdict(hundred["gateway"]["steady"][own]["p99"], 50),
        ],
        [
            "First burst of 50 streams, p95 below 50 ms",
            verdict(added(fifty, "burst")["p95"], 50),
            verdict(fifty["gateway"]["burst"][own]["p95"], 50),
        ],
        [
            "First burst of 100 streams, p99 below 50 ms",
            verdict(added(hundred, "burst")["p99"], 50),
            verdict(hundred["gateway"]["burst"][own]["p99"], 50),
        ],
    ]
    return table(["Target", "Measured by the client", "Measured by the gateway"], rows)


def machine_text(results: Result) -> str:
    """Where and when the numbers were measured."""
    date = datetime.fromisoformat(results["date"])
    return (
        f"{results['cpu']}, {results['cores']} cores and {results['memory_gb']} GB for Docker "
        f"({results['system']}), {results['free_memory_gb']} GB of it free after the start, "
        f"{results['gateway_workers']} gateway workers, "
        f"{date.day} {date:%B %Y}, commit `{results['commit']}`"
    )


def section(results: Result) -> str:
    """Everything about one machine."""
    steps = results["climb"]
    last, before = steps[-1]["gateway"], [step["gateway"]["streams"] for step in steps[:-1]]
    traces = results["postgres_stops"]["traces"]
    first = results["provider_dies"]["gateway"]["first_provider"]
    ladder = f"The last step without trouble was {before[-1]} streams. " if before else ""
    beyond = beyond_text(results["climb_without_limit"]) if "climb_without_limit" in results else []
    return "\n".join(
        [
            f"\n## {results['machine']}\n",
            f"{machine_text(results)}.\n",
            targets_table(results),
            "### 50 and 100 streams\n",
            overhead_table([results["streams_50"], results["streams_100"]]),
            "### More and more streams\n",
            "The number of streams grows until more than 1% of the requests fail, or until the "
            f"gateway adds more than a second at p95. {ladder}"
            f"The climb ended at {last['streams']}.\n",
            overhead_table(steps),
            usage_table(steps),
            *beyond,
            "### A provider dies\n",
            f"50 streams. At half time {first}, which answers first until then, begins to refuse "
            "every request with status 503. The slow requests of the second half tried it, waited "
            "a moment, tried it again and went to another model. When its circuit breaker is open, "
            "requests go to the other model at once.\n",
            halves_table(results["provider_dies"]),
            "### Postgres stops\n",
            "50 streams. At half time the database is killed.\n",
            halves_table(results["postgres_stops"]),
            f"The database was started again, and after {traces['seconds_until_saved']} s "
            f"{traces['saved']} of {traces['sent']} traces were in it.\n",
        ]
    )


def beyond_text(steps: list[Result]) -> list[str]:
    """What happens when the gateway takes every request."""
    return [
        "### Without the limit on requests in flight\n",
        "Each worker refuses requests above a number in flight, and that ended the climb. Here the "
        "same steps run without this limit, to see what it protects from.\n",
        overhead_table(steps),
        usage_table(steps),
    ]


def summary(results: Result) -> str:
    """The part for the README."""
    dies = results["provider_dies"]["gateway"]["second_half"]
    stops = results["postgres_stops"]
    # The last step is the one that ended the climb.
    calm = results["climb"][:-1] or results["climb"]
    most = calm[-1]["gateway"]
    rows = [
        *(
            [
                f"{result['gateway']['streams']} streams",
                three(added(result)),
                three(added(result, "burst")),
                failures(result["gateway"]["steady"]),
            ]
            for result in (results["streams_50"], results["streams_100"], calm[-1])
        ),
        [
            "50 streams, the first provider is down",
            three(added(results["provider_dies"], "second_half")),
            "–",
            failures(dies),
        ],
        [
            "50 streams, Postgres is down",
            three(added(stops, "second_half")),
            "–",
            failures(stops["gateway"]["second_half"]),
        ],
    ]
    head = ["Load", "Added to the first token, ms", "In the first burst, ms", "Failed"]
    return (
        f"**{results['machine']}**: {machine_text(results)}. Times are p50 / p95 / p99.\n\n"
        + table(head, rows)
        + f"\n{most['streams']} streams were {most['requests_per_second']:g} requests per second.\n"
    )


def main() -> None:
    """Write both files."""
    paths = sorted((ROOT / "loadtest" / "results").glob("*.json"))
    results = [json.loads(path.read_text()) for path in paths]
    REPORT.write_text(INTRODUCTION + "".join(map(section, results)))
    text = README.read_text()
    before, rest = text.split(BEGIN)
    after = rest.split(END)[1]
    README.write_text(before + BEGIN + "\n".join(map(summary, results)) + END + after)


if __name__ == "__main__":
    main()
