"""An update of the gateway while requests arrive, on the platform that `make dev` starts."""

import asyncio
import os
import subprocess

import httpx2

URL = os.environ.get("URL", "http://localhost:8080")
WORDS = 200
SET_ANSWERS = """
import json, sys, urllib.request
for provider in ("groq", "gemini", "openai", "anthropic"):
    body = json.dumps({"provider": provider} | json.loads(sys.argv[1])).encode()
    headers = {"content-type": "application/json"}
    url = "http://localhost:8000/mock/behaviour"
    urllib.request.urlopen(urllib.request.Request(url, body, headers))
"""


def set_answers(behaviour: str) -> None:
    """Change how the mock providers answer. Only the containers can reach them."""
    command = ["docker", "exec", "tomato-mockllm-1", "python", "-c", SET_ANSWERS, behaviour]
    subprocess.run(command, check=True)


async def ask(http: httpx2.AsyncClient, number: int) -> tuple[int, str]:
    """Stream one answer to the end, and return its status and body."""
    body = {
        "model": "auto",
        "stream": True,
        "messages": [{"role": "user", "content": f"question-{number}"}],
    }
    response = await http.post("/v1/chat/completions", json=body)
    return response.status_code, response.text


async def test_an_update_loses_no_request() -> None:
    """The old gateway finishes a long answer, and new requests wait for the new gateway."""
    async with httpx2.AsyncClient(base_url=URL, timeout=60) as http:
        team = await http.post("/api/eval/team", json={"rpm": 10_000})
        http.headers |= {
            "authorization": f"Bearer {team.json()['api_key']}",
            "cache-control": "no-cache",
        }
        set_answers(f'{{"answer_words": {WORDS}, "chunk_ms": 20}}')
        try:
            long = asyncio.create_task(ask(http, 0))
            await asyncio.sleep(1)
        finally:
            set_answers("{}")
        update = await asyncio.create_subprocess_exec("docker", "restart", "tomato-gateway-1")
        short = []
        while update.returncode is None:
            short.append(asyncio.create_task(ask(http, len(short) + 1)))
            await asyncio.sleep(0.1)
        status, text = await long
        assert status == 200
        assert f"word{WORDS - 1}" in text
        for number, (status, text) in enumerate(await asyncio.gather(*short), start=1):
            assert status == 200, text
            assert f"question-{number}" in text
            assert text.endswith("data: [DONE]\n\n")
