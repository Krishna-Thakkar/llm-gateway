"""Starts the real services as separate processes, so that tests talk to them over HTTP."""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx2
import pytest
import redis
from helpers import Client

from tomato.shared.settings import Settings

StartService = Callable[..., str]

ADMIN = ("admin@example.com", "admin-password")
VIEWER = ("viewer@example.com", "viewer-password")
# For every control plane, because one that starts makes the users in the table equal to its own.
LOGINS = {
    "ADMIN_EMAIL": ADMIN[0],
    "ADMIN_PASSWORD": ADMIN[1],
    "VIEWER_EMAIL": VIEWER[0],
    "VIEWER_PASSWORD": VIEWER[1],
}


# The key of the refund agent, which the control plane and the agent must both know.
AGENT = {"AGENT_API_KEY": "tmt_refund-agent-of-the-tests"}


def free_port() -> int:
    """Ask the system for an unused port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def logs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The file that all services write to."""
    path = tmp_path_factory.mktemp("logs") / "services.log"
    path.touch()
    return path


@pytest.fixture(scope="session")
def read_logs(logs: Path) -> Callable[[], str]:
    """Return a function that gives everything the services have logged."""
    return logs.read_text


@pytest.fixture(scope="session")
def start_service(logs: Path) -> Iterator[StartService]:
    """Return a function that starts a service and gives its URL. All stop when the run ends."""
    running: list[subprocess.Popen[bytes]] = []

    def start(module: str, env: dict[str, str], healthy: bool = True) -> str:
        """Start `tomato.<module>.app` and wait until it is healthy, or until it answers at all."""
        port = free_port()
        command = [sys.executable, "-m", "uvicorn", f"tomato.{module}.app:app"]
        options = ["--port", str(port), "--log-level", "warning"]
        with logs.open("ab") as output:
            process = subprocess.Popen(
                [*command, *options], env=os.environ | env, stdout=output, stderr=output
            )
        running.append(process)
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"{module} stopped while starting:\n{logs.read_text()}")
            try:
                if httpx2.get(f"{url}/healthz").status_code == 200 or not healthy:
                    return url
            except httpx2.TransportError:
                pass
            time.sleep(0.05)
        raise RuntimeError(f"{module} did not become ready:\n{logs.read_text()}")

    yield start
    for process in running:
        process.terminate()
    for process in running:
        process.wait(timeout=10)


@pytest.fixture(scope="session")
def mock_url(start_service: StartService) -> str:
    """The mock provider service, shared by all tests."""
    return start_service("mockllm", {})


class MockProviders:
    """Sets how the mock providers behave and shows what they received."""

    def __init__(self, url: str) -> None:
        """Use the running mock service."""
        self.url = url

    def behave(self, provider: str, **behaviour: object) -> None:
        """Change how one provider acts."""
        response = httpx2.post(
            f"{self.url}/mock/behaviour", json={"provider": provider} | behaviour
        )
        response.raise_for_status()

    def requests(self) -> list[dict]:
        """Every request the providers received since the test began."""
        return httpx2.get(f"{self.url}/mock/requests").json()

    def reset(self) -> None:
        """Forget all requests and behaviours."""
        httpx2.delete(f"{self.url}/mock/requests")


@pytest.fixture
def mock_providers(mock_url: str) -> MockProviders:
    """Mock providers in their normal state."""
    providers = MockProviders(mock_url)
    providers.reset()
    return providers


@pytest.fixture(scope="session")
def stores() -> redis.Redis:
    """Empty Redis and Postgres with the current tables. Returns the Redis connection."""
    alembic = [sys.executable, "-m", "alembic"]
    subprocess.run([*alembic, "downgrade", "base"], check=True)
    subprocess.run([*alembic, "upgrade", "head"], check=True)
    connection = redis.Redis.from_url(Settings().redis_url)
    connection.flushall()
    return connection


@pytest.fixture(scope="session")
def control_url(stores: redis.Redis, start_service: StartService) -> str:
    """The control plane with test hooks on, republishing every second."""
    env = {
        "ENABLE_TEST_HOOKS": "true",
        "CONFIG_REPUBLISH_SECONDS": "1",
    }
    return start_service("control", env | LOGINS | AGENT)


def log_in(url: str, login: tuple[str, str]) -> httpx2.Client:
    """A browser that is logged in."""
    browser = httpx2.Client(base_url=url)
    response = browser.post("/api/login", json={"email": login[0], "password": login[1]})
    assert response.status_code == 200, response.text
    return browser


@pytest.fixture
def admin(control_url: str) -> Iterator[httpx2.Client]:
    """Someone who can edit."""
    browser = log_in(control_url, ADMIN)
    yield browser
    browser.close()


@pytest.fixture
def viewer(control_url: str) -> Iterator[httpx2.Client]:
    """Someone who can only read."""
    browser = log_in(control_url, VIEWER)
    yield browser
    browser.close()


@pytest.fixture
def closed_breakers(stores: redis.Redis) -> None:
    """Forget failures from earlier tests, and wait until the gateway has noticed."""
    open_before = any(b"open_until" in state for state in stores.hvals("breakers"))
    stores.delete("breakers")
    if open_before:
        time.sleep(0.2)


@pytest.fixture
def new_key(control_url: str, closed_breakers: None) -> Callable[..., str]:
    """Return a function that creates a team and gives its API key."""

    def create(**options: object) -> str:
        """Create a team with the given limits."""
        response = httpx2.post(f"{control_url}/api/eval/team", json=options)
        response.raise_for_status()
        return response.json()["api_key"]

    return create


@pytest.fixture(scope="session")
def gateway_url(control_url: str, mock_url: str, start_service: StartService) -> str:
    """The gateway, with mock providers and short waits."""
    env = {
        "MOCK_PROVIDERS_URL": mock_url,
        "FIRST_TOKEN_TIMEOUT_SECONDS": "1",
        "CONFIG_REFRESH_SECONDS": "1",
        "MAX_BODY_BYTES": "100000",
        "ENABLE_TEST_HOOKS": "true",
        "BREAKER_COOLDOWN_SECONDS": "1",
        "BREAKER_REFRESH_SECONDS": "0.05",
        "TOPIC_TIMEOUT_SECONDS": "0.5",
    }
    return start_service("gateway", env)


@pytest.fixture(scope="session")
def trace_worker(stores: redis.Redis) -> Iterator[None]:
    """The real worker, as its own process."""
    env = os.environ | {"TRACE_RETRY_SECONDS": "0.2"}
    process = subprocess.Popen([sys.executable, "-m", "tomato.workers.traces"], env=env)
    yield
    process.terminate()
    process.wait(timeout=10)


@pytest.fixture
def client(
    gateway_url: str,
    new_key: Callable[..., str],
    mock_providers: MockProviders,
    trace_worker: None,
) -> Client:
    """A new team, with the worker running."""
    return Client(gateway_url, new_key())
