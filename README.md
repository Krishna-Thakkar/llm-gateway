# Tomato AI Platform

An LLM gateway with one OpenAI-compatible API in front of OpenAI, Anthropic, Gemini and Groq. Teams get their own API keys, and a request can move between providers without the caller noticing.

```mermaid
flowchart LR
    app[Your app<br/>any OpenAI SDK] -->|/v1| caddy[Caddy]
    admin[Admin] -->|/api| caddy
    caddy --> gateway[Gateway]
    caddy --> control[Control plane]
    control --> postgres[(Postgres)]
    control -->|publishes config| redis[(Redis)]
    gateway -->|reads config| redis
    gateway --> providers[OpenAI, Anthropic,<br/>Gemini, Groq]
```

- [ARCHITECTURE.md](ARCHITECTURE.md) explains how it is built and why.
- [docs/SPEC.md](docs/SPEC.md) lists every feature and the checks that prove it.

## Quick start

You need Docker and [uv](https://docs.astral.sh/uv/). No provider keys are needed, because this uses mock providers.

```bash
make dev                               # starts everything on http://localhost:8080
make verify URL=http://localhost:8080  # checks it from the outside
make stop
```

Create a team and send a request:

```bash
KEY=$(curl -s -X POST localhost:8080/api/eval/team | python3 -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')

curl localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Hello"}]}'
```

Or with the OpenAI SDK, where only the address and the key change:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8080/v1", api_key=KEY)
stream = client.chat.completions.create(
    model="claude-haiku-5-5",
    messages=[{"role": "user", "content": "Hello"}],
    stream=True,
)
for chunk in stream:
    print(chunk.choices[0].delta.content or "", end="")
```

`model` can be a model name from `GET /v1/models`, one of the team's routes, or anything else, such as `auto`, to use the team's default route.

Every answer carries these headers:

| Header | Meaning |
|---|---|
| `x-tomato-trace-id` | ID of the request |
| `x-tomato-provider`, `x-tomato-model` | Who answered |
| `x-tomato-overhead-ms` | Time spent in the gateway before the answer began, without the provider's part |

## Run it on a server

You need an Ubuntu server that you can reach with SSH as root, and a domain name that points to it.

```bash
cp .env.example .env                     # fill in the keys, a database password and the domain
deploy/setup.sh root@your-server         # installs Docker and opens ports 22, 80 and 443
scp .env root@your-server:/opt/tomato/.env
deploy/deploy.sh root@your-server        # run again to update
make verify URL=https://your-domain
```

## Feature status

| Feature | Status | Code | Check |
|---|---|---|---|
| OpenAI-compatible chat API with streaming and tool calls | Done | [gateway/](src/tomato/gateway) | [test_openai_sdk.py](tests/contract/test_openai_sdk.py) |
| Adapters for OpenAI, Anthropic, Gemini and Groq | Done | [providers/](src/tomato/gateway/providers) | [test_providers.py](tests/unit/test_providers.py) |
| API keys per team, live as soon as they are created | Done | [config_store.py](src/tomato/gateway/config_store.py) | [test_gateway.py](tests/integration/test_gateway.py) |
| Routing policies | Partial. Models that cannot serve a request are skipped, but the policies do not order the rest yet | [policy.py](src/tomato/gateway/routing/policy.py) | [test_openai_sdk.py](tests/contract/test_openai_sdk.py) |
| Fallback, retries and circuit breaker | Not started | | |
| Rate limits and budgets | Not started. Limits are stored but not enforced | | |
| Traces and admin UI | Not started | | |
| Guardrails and semantic cache | Not started | | |
| Prompt registry and evals | Not started | | |
| Refund agent, MCP server | Not started | | |

## Development

```bash
make test   # starts a throwaway Redis and Postgres, then runs all tests
make lint
```

Tests run against real Redis and Postgres. Providers are replaced by [mockllm](src/tomato/mockllm/app.py), which copies the quirks of each real API, such as Gemini leaving out the index of a streamed tool call.
