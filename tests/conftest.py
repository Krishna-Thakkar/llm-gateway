"""Starts the real services as separate processes, so that tests talk to them over HTTP."""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator

import httpx2
import pytest

StartService = Callable[[str, dict[str, str]], str]


def free_port() -> int:
    """Ask the system for an unused port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def start_service() -> Iterator[StartService]:
    """Return a function that starts a service and gives its URL. All stop when the run ends."""
    running: list[subprocess.Popen[bytes]] = []

    def start(module: str, env: dict[str, str]) -> str:
        """Start `tomato.<module>.app` and wait until it answers."""
        port = free_port()
        command = [sys.executable, "-m", "uvicorn", f"tomato.{module}.app:app"]
        options = ["--port", str(port), "--log-level", "warning"]
        process = subprocess.Popen([*command, *options], env=os.environ | env)
        running.append(process)
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"{module} stopped while starting")
            try:
                if httpx2.get(f"{url}/healthz").status_code == 200:
                    return url
            except httpx2.TransportError:
                time.sleep(0.05)
        raise RuntimeError(f"{module} did not become ready")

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
