"""Creates demo teams and sends real requests as them, so that the dashboard shows real numbers.

Usage: python scripts/seed.py https://example.com [requests]

It logs in with ADMIN_EMAIL and ADMIN_PASSWORD from the environment, or with the login of
`make dev`. Teams that exist already are used again with a new key, which is revoked at the end.
The first run also creates a prompt with two versions and a dataset, and compares the versions on
two models. Mock models only repeat the question, so with them every answer in it is wrong. The
customer support team tries out a second model in an A/B test, and the order search team with shadow
traffic. An answer in the A/B test gets good feedback if it was not cut off.
Every run also starts a few conversations with the refund agent.
"""

import json
import os
import random
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2

PARALLEL = 8
DEFAULT_REQUESTS = 100
MAX_TOKENS = 150
# One request in this many is sent while a provider seems to be down.
FAILURE_EVERY = 12
REFUND_DECISION = Path(__file__).with_name("refund_decision.json")
# The first two of these that are in use.
EVAL_MODELS = ["gpt-6-luna", "gemini-3.5-flash-lite", "claude-haiku-5-5", "openai/gpt-oss-20b"]

# The first two of these in use answer the A/B test, and the second one gets the shadow traffic.
TEST_MODELS = ["claude-haiku-5-5", "gpt-6-luna", "gemini-3.5-flash-lite", "openai/gpt-oss-20b"]

# The name of the routes that try something out. For teams without one it is an unknown model name,
# which takes their default route.
TRIAL = "trial"

TEAMS: list[dict[str, Any]] = [
    {"name": "Customer support", "monthly_budget_inr": "500", "default_route": "best_quality"},
    {"name": "Order search", "monthly_budget_inr": "200", "default_route": "fastest"},
    {"name": "Marketing", "monthly_budget_inr": "150", "default_route": "cheapest"},
    {"name": "Delivery updates", "monthly_budget_inr": "100", "default_route": "cheapest"},
]
QUESTIONS = [
    "How long does a refund take after a cancelled order?",
    "Write a short message that tells a customer that their parcel arrives tomorrow.",
    "Which of these is a return reason: too small, wrong colour, nice packaging?",
    "Summarise in one sentence: the parcel left Pune on Monday and reached Mumbai on Tuesday.",
    "Suggest three names for a sale on kitchen products.",
    "A customer says the box was open. What should I ask them first?",
    "Translate into Hindi: your order has been delivered.",
    "Explain cash on delivery to a new customer in two sentences.",
    "How do I change my delivery address?",
    "What are the steps to change my delivery address?",
    "Refund kitne din mein milta hai?",
    "मेरा ऑर्डर कहाँ है?",
    "My number is 98765 43210. When does the courier call me?",
]

# Each one is about the customer's order at this position.
CUSTOMERS = [
    (0, "One of the two paneer rolls in {} was missing."),
    (1, "{} never arrived."),
    (3, "{} mein raita kharab tha, paisa wapas karo."),
]


class Admin:
    """The admin API, as someone who is logged in."""

    def __init__(self, url: str) -> None:
        """Log in as an admin."""
        self.http = httpx2.Client(base_url=url, timeout=30)
        login = {
            "email": os.environ.get("ADMIN_EMAIL", "admin@example.com"),
            "password": os.environ.get("ADMIN_PASSWORD", "admin"),
        }
        self.http.post("/api/login", json=login).raise_for_status()

    def find_or_create(self, settings: dict[str, Any]) -> str:
        """The ID of the team with this name."""
        for team in self.http.get("/api/teams").raise_for_status().json():
            if team["name"] == settings["name"]:
                return team["id"]
        body = {"monthly_token_budget": None, "blocked_topics": []} | settings
        return self.http.post("/api/teams", json=body).raise_for_status().json()["id"]

    def new_key(self, team_id: str) -> dict[str, str]:
        """A key for this run."""
        response = self.http.post(f"/api/teams/{team_id}/keys", json={"rpm": 600})
        return response.raise_for_status().json()

    def add_route(self, team_id: str, name: str, **settings: object) -> None:
        """Give a team a route that tries something out, unless it has one."""
        known = self.http.get("/api/routes").raise_for_status().json()
        if (team_id, name) in [(route["team_id"], route["name"]) for route in known]:
            return
        body = {"policy": "best_quality", "candidates": [], "ab": None, "shadow": None}
        self.post("/api/routes", body | {"team_id": team_id, "name": name} | settings)

    def models(self) -> list[str]:
        """The models in use."""
        return [model["name"] for model in self.http.get("/api/models").raise_for_status().json()]

    def revoke(self, team_id: str, key_id: str) -> None:
        """Stop a key."""
        self.http.delete(f"/api/teams/{team_id}/keys/{key_id}").raise_for_status()

    def compare_prompts(self) -> None:
        """Create the refund prompt and its dataset, and run both versions, but only once."""
        demo = json.loads(REFUND_DECISION.read_text())
        name, (first, second) = demo["prompt"], demo["versions"]
        if self.http.get(f"/api/prompts/{name}").status_code == 200:
            return
        self.post("/api/prompts", {"name": name, "messages": first})
        self.post(f"/api/prompts/{name}/versions", {"messages": second})
        self.post(f"/api/prompts/{name}/promote", {"version": 1})
        dataset = self.post("/api/datasets", demo["dataset"])
        in_use = [row["model"] for row in self.http.get("/api/breakers").raise_for_status().json()]
        models = [model for model in EVAL_MODELS if model in in_use][:2]
        body = {"prompt": name, "versions": [1, 2], "models": models, "dataset_id": dataset["id"]}
        run_id = self.post("/api/eval-runs", body)["id"]
        while not (run := self.http.get(f"/api/eval-runs/{run_id}").json())["finished_at"]:
            time.sleep(1)
        for result in run["combinations"]:
            share = f"{result['correct']} of {result['answers']} correct"
            print(f"{name} version {result['version']} on {result['model']}: {share}")

    def write_to_agent(self) -> None:
        """Let a few customers ask for a refund."""
        for order, message in CUSTOMERS:
            start = self.post("/agent/conversations", {})
            text = message.format(start["orders"][order]["id"])
            path = f"/agent/conversations/{start['id']}/messages"
            self.http.post(path, json={"text": text}, timeout=130).raise_for_status()
        print(f"{len(CUSTOMERS)} conversations with the refund agent")

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """Create something."""
        return self.http.post(path, json=body).raise_for_status().json()


def ask(url: str, key: str, providers: list[str], number: int) -> str:
    """Send one request, and return who answered or what went wrong."""
    headers = {"authorization": f"Bearer {key}", "x-tomato-session-id": f"seed-{number // 5}"}
    if providers and number % FAILURE_EVERY == 0:
        headers["x-tomato-chaos"] = f"fail-provider={random.choice(providers)}"
    body = {
        "model": TRIAL,
        "messages": [{"role": "user", "content": random.choice(QUESTIONS)}],
        "max_tokens": MAX_TOKENS,
        "stream": number % 2 == 0,
    }
    response = httpx2.post(f"{url}/v1/chat/completions", json=body, headers=headers, timeout=130)
    if response.status_code != 200:
        return f"{response.status_code} {response.json()['error']['code']}"
    if "x-tomato-variant" in response.headers:
        cut_off = '"finish_reason":"length"' in response.text.replace(" ", "")
        body = {"trace_id": response.headers["x-tomato-trace-id"], "score": 0 if cut_off else 1}
        httpx2.post(f"{url}/v1/feedback", json=body, headers=headers).raise_for_status()
    if response.headers["x-tomato-cache"] == "hit":
        return "the cache"
    return response.headers["x-tomato-model"]


def main() -> None:
    """Create the teams, send the requests and print who answered."""
    url = sys.argv[1].rstrip("/")
    requests = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_REQUESTS
    admin = Admin(url)
    hooks = httpx2.get(f"{url}/api/eval/providers")
    providers = hooks.json()["providers"] if hooks.status_code == 200 else []
    teams = [admin.find_or_create(settings) for settings in TEAMS]
    first, second = [model for model in TEST_MODELS if model in admin.models()][:2]
    variants = [
        {"name": "today", "weight": 70, "model": first},
        {"name": "new", "weight": 30, "model": second},
    ]
    admin.add_route(teams[0], TRIAL, ab={"variants": variants})
    shadow = {"model": second, "percent": 50}
    # The first one answers. The other takes over when the provider is down.
    admin.add_route(teams[1], TRIAL, candidates=[first, second], shadow=shadow)
    keys = {team: admin.new_key(team) for team in teams}
    # The first teams are busier than the last ones.
    weights = range(len(teams), 0, -1)
    choices = random.choices(teams, weights, k=requests)
    with ThreadPoolExecutor(PARALLEL) as pool:
        numbers = range(requests)
        answers = pool.map(lambda n: ask(url, keys[choices[n]]["api_key"], providers, n), numbers)
        for answer, times in Counter(answers).most_common():
            print(f"{times:5}  {answer}")
    for team, key in keys.items():
        admin.revoke(team, key["id"])
    admin.compare_prompts()
    admin.write_to_agent()


if __name__ == "__main__":
    main()
