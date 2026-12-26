"""The prompt registry: versions, promotion, and what the gateway does with them."""

import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx2
import pytest
import redis
from conftest import MockProviders
from helpers import Client, saved, user

from tomato.shared.prompts import prompt_key

Messages = list[dict[str, str]]


def system(text: str) -> dict[str, str]:
    """A message with instructions."""
    return {"role": "system", "content": text}


V1 = [system("Version one."), user("Order {{order_id}}: {{reason}}")]
V2 = [system("Version two."), user("Order {{order_id}}: {{reason}}")]
VALUES = {"order_id": "TOM-1042", "reason": "arrived cold"}


@pytest.fixture
def prompt(admin: httpx2.Client) -> str:
    """The name of a prompt with two versions, of which the first is in production."""
    name = f"refund-{uuid.uuid4().hex[:8]}"
    create(admin, name, V1)
    response = admin.post(f"/api/prompts/{name}/versions", json={"messages": V2})
    assert response.status_code == 201, response.text
    promote(admin, name, 1)
    return name


def create(admin: httpx2.Client, name: str, messages: Messages) -> dict[str, Any]:
    """Save a new prompt."""
    response = admin.post("/api/prompts", json={"name": name, "messages": messages})
    assert response.status_code == 201, response.text
    return response.json()


def promote(admin: httpx2.Client, name: str, version: int) -> None:
    """Move the production label."""
    response = admin.post(f"/api/prompts/{name}/promote", json={"version": version})
    assert response.status_code == 200, response.text
    assert response.json()["production_version"] == version


def ask(client: Client, name: str, /, **options: object) -> httpx2.Response:
    """A request that names a prompt and has no messages of its own."""
    use = {"name": name, "variables": VALUES} | options
    return client.chat(messages=None, prompt=use)


# The registry


def test_versions_are_numbered_and_kept(admin: httpx2.Client, prompt: str) -> None:
    """The old text stays readable, with the variables that a caller has to send."""
    shown = admin.get(f"/api/prompts/{prompt}").json()
    first, second = shown["versions"]
    assert (first["version"], second["version"], shown["production_version"]) == (1, 2, 1)
    assert (first["messages"], second["messages"]) == (V1, V2)
    assert first["variables"] == ["order_id", "reason"]
    assert first["created_by"] == "admin@example.com"
    assert prompt in [row["name"] for row in admin.get("/api/prompts").json()]


def test_versions_saved_at_once_get_different_numbers(admin: httpx2.Client, prompt: str) -> None:
    """Both texts are kept."""

    def save(number: int) -> int:
        """Save one more version."""
        body = {"messages": [user(f"text {number}")]}
        return admin.post(f"/api/prompts/{prompt}/versions", json=body).status_code

    with ThreadPoolExecutor(5) as pool:
        assert list(pool.map(save, range(5))) == [201] * 5
    versions = admin.get(f"/api/prompts/{prompt}").json()["versions"]
    assert [version["version"] for version in versions] == [1, 2, 3, 4, 5, 6, 7]
    texts = {version["messages"][0]["content"] for version in versions[2:]}
    assert texts == {f"text {number}" for number in range(5)}


@pytest.mark.parametrize("name", ["", "Refund", "a b", "a/b", "-a", "a" * 65])
def test_a_bad_name_is_refused(admin: httpx2.Client, name: str) -> None:
    """The name is part of an address and of a Redis key."""
    response = admin.post("/api/prompts", json={"name": name, "messages": V1})
    assert (response.status_code, response.json()["error"]["param"]) == (422, "name")


def test_a_name_is_used_once(admin: httpx2.Client, prompt: str) -> None:
    """A second prompt with this name would hide the first."""
    response = admin.post("/api/prompts", json={"name": prompt, "messages": V1})
    assert (response.status_code, response.json()["error"]["code"]) == (409, "name_taken")


def test_a_viewer_can_only_read(viewer: httpx2.Client, prompt: str) -> None:
    """A prompt decides what every caller gets."""
    assert viewer.get(f"/api/prompts/{prompt}").status_code == 200
    for path, body in (
        ("/api/prompts", {"name": "mine", "messages": V1}),
        (f"/api/prompts/{prompt}/versions", {"messages": V1}),
        (f"/api/prompts/{prompt}/promote", {"version": 2}),
    ):
        assert viewer.post(path, json=body).status_code == 403


def test_only_a_known_version_is_promoted(admin: httpx2.Client, prompt: str) -> None:
    """Production never points to nothing."""
    for path in (f"/api/prompts/{prompt}/promote", "/api/prompts/unknown/promote"):
        assert admin.post(path, json={"version": 9}).status_code == 404
    assert admin.get(f"/api/prompts/{prompt}").json()["production_version"] == 1


# The gateway


async def test_the_production_version_is_filled_in(
    client: Client, prompt: str, mock_providers: MockProviders
) -> None:
    """The provider gets plain messages. The caller and the trace see which version it was."""
    response = ask(client, prompt)
    assert response.status_code == 200, response.text
    assert response.headers["x-tomato-prompt"] == f"{prompt}/1"
    [sent] = mock_providers.requests()
    assert sent["body"]["messages"] == [
        {"role": "system", "content": "Version one."},
        {"role": "user", "content": "Order TOM-1042: arrived cold"},
    ]
    assert "prompt" not in sent["body"]
    trace = await saved(response)
    assert (trace["prompt_name"], trace["prompt_version"]) == (prompt, 1)


def test_messages_of_the_request_come_after_the_prompt(
    client: Client, prompt: str, mock_providers: MockProviders
) -> None:
    """A version can be named by its number."""
    use = {"name": prompt, "version": 2, "variables": VALUES}
    response = client.chat(messages=[user("Answer in Hindi.")], prompt=use)
    assert response.headers["x-tomato-prompt"] == f"{prompt}/2"
    messages = mock_providers.requests()[0]["body"]["messages"]
    assert [message["content"] for message in messages] == [
        "Version two.",
        "Order TOM-1042: arrived cold",
        "Answer in Hindi.",
    ]


def test_personal_data_in_a_variable_is_replaced(
    client: Client, prompt: str, mock_providers: MockProviders
) -> None:
    """A variable is the most likely place for a phone number."""
    response = ask(client, prompt, variables={"order_id": 9876543210, "reason": "a@example.com"})
    assert response.status_code == 200
    sent = mock_providers.requests()[0]["body"]["messages"][1]["content"]
    assert sent == "Order [PHONE_1]: [EMAIL_1]"


@pytest.mark.parametrize(
    ("options", "status", "code", "field"),
    [
        ({"variables": {"reason": "x"}}, 400, "missing_variable", "prompt.variables.order_id"),
        ({"variables": None}, 400, "missing_variable", "prompt.variables.order_id"),
        ({"version": 9}, 404, "prompt_not_found", "prompt.version"),
        ({"name": "unknown"}, 404, "prompt_not_found", "prompt.name"),
        ({"version": "latest"}, 400, "invalid_value", "prompt.version"),
        ({"variables": {"order_id": ["x"]}}, 400, "invalid_value", "prompt.variables.order_id"),
    ],
)
def test_mistakes_are_explained(
    client: Client,
    prompt: str,
    mock_providers: MockProviders,
    options: dict[str, Any],
    status: int,
    code: str,
    field: str,
) -> None:
    """The error names what is wrong, and no provider is called."""
    response = ask(client, prompt, **options)
    error = response.json()["error"]
    assert (response.status_code, error["code"]) == (status, code)
    assert error["param"].startswith(field)
    assert mock_providers.requests() == []


def test_nothing_is_in_production_until_someone_promotes(
    client: Client, admin: httpx2.Client
) -> None:
    """A version can be tried by its number before that."""
    name = f"new-{uuid.uuid4().hex[:8]}"
    create(admin, name, V1)
    response = ask(client, name)
    assert (response.status_code, response.json()["error"]["code"]) == (400, "prompt_not_promoted")
    assert ask(client, name, version=1).status_code == 200


def test_a_promotion_reaches_running_traffic(
    client: Client, admin: httpx2.Client, prompt: str
) -> None:
    """No request fails, no old version comes back, and it takes about a second at most."""
    answers: list[tuple[float, int, str]] = []
    deadline = time.monotonic() + 2.5

    def keep_asking(_: int) -> None:
        """One caller who never stops."""
        while time.monotonic() < deadline:
            started = time.monotonic()
            response = ask(client, prompt)
            version = response.headers.get("x-tomato-prompt", "")
            answers.append((started, response.status_code, version))

    with ThreadPoolExecutor(4) as pool:
        callers = pool.map(keep_asking, range(4))
        time.sleep(0.5)
        promote(admin, prompt, 2)
        promoted = time.monotonic()
        time.sleep(1)
        promote(admin, prompt, 1)
        rolled_back = time.monotonic()
        list(callers)
    assert {status for _, status, _ in answers} == {200}
    settled = [v for t, _, v in answers if promoted + 0.2 < t < rolled_back - 0.1]
    assert settled and set(settled) == {f"{prompt}/2"}
    after = [v for t, _, v in answers if t > rolled_back + 0.2]
    assert after and set(after) == {f"{prompt}/1"}


def test_the_cache_keeps_versions_apart(client: Client, admin: httpx2.Client, prompt: str) -> None:
    """Otherwise a promotion would go on giving the answers of the old version."""
    same_text = [user("Order {{order_id}}: {{reason}}")]
    name = f"cached-{uuid.uuid4().hex[:8]}"
    create(admin, name, same_text)
    admin.post(f"/api/prompts/{name}/versions", json={"messages": same_text})

    def cache_result(version: int) -> str:
        """What the cache did with this version."""
        use = {"name": name, "version": version, "variables": VALUES}
        response = client.chat({"cache-control": "max-age=60"}, messages=None, prompt=use)
        time.sleep(0.05)
        return response.headers["x-tomato-cache"]

    assert [cache_result(v) for v in (1, 1, 2, 2)] == ["miss", "hit", "miss", "hit"]


def test_an_emptied_redis_gets_its_prompts_back(
    client: Client, prompt: str, stores: redis.Redis, new_key: Callable[..., str]
) -> None:
    """The control plane writes all of them at regular times."""
    stores.delete(prompt_key(prompt))
    deadline = time.monotonic() + 5
    while not stores.exists(prompt_key(prompt)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ask(client, prompt).status_code == 200
