"""Creates demo teams and sends real requests as them, so that the dashboard shows real numbers.

Usage: python scripts/seed.py https://example.com [requests]

It logs in with ADMIN_EMAIL and ADMIN_PASSWORD from the environment, or with the login of
`make dev`. Teams that exist already are used again with a new key, which is revoked at the end.
"""

import os
import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx2

PARALLEL = 8
DEFAULT_REQUESTS = 100
MAX_TOKENS = 150
# One request in this many is sent while a provider seems to be down.
FAILURE_EVERY = 12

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

    def revoke(self, team_id: str, key_id: str) -> None:
        """Stop a key."""
        self.http.delete(f"/api/teams/{team_id}/keys/{key_id}").raise_for_status()


def ask(url: str, key: str, providers: list[str], number: int) -> str:
    """Send one request, and return who answered or what went wrong."""
    headers = {"authorization": f"Bearer {key}", "x-tomato-session-id": f"seed-{number // 5}"}
    if providers and number % FAILURE_EVERY == 0:
        headers["x-tomato-chaos"] = f"fail-provider={random.choice(providers)}"
    body = {
        "model": "auto",
        "messages": [{"role": "user", "content": random.choice(QUESTIONS)}],
        "max_tokens": MAX_TOKENS,
        "stream": number % 2 == 0,
    }
    response = httpx2.post(f"{url}/v1/chat/completions", json=body, headers=headers, timeout=130)
    if response.status_code != 200:
        return f"{response.status_code} {response.json()['error']['code']}"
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


if __name__ == "__main__":
    main()
