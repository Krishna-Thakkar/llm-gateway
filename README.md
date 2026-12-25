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

`model` can be:

- a model name from `GET /v1/models`. If that model fails, another one answers.
- a route of the team. Every team starts with `cheapest`, `fastest` and `best_quality`.
- anything else, such as `auto`, which uses the team's default route.

To see a fallback, pretend that a provider is down. This works only when test hooks are on, as they are in `make dev`:

```bash
curl -i localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer $KEY" \
  -H "X-Tomato-Chaos: fail-provider=openai" \
  -d '{"model": "gpt-6-luna", "messages": [{"role": "user", "content": "Hello"}]}'
```

Every answer carries these headers:

| Header | Meaning |
|---|---|
| `x-tomato-trace-id` | ID of the request |
| `x-tomato-provider`, `x-tomato-model` | Who answered |
| `x-tomato-fallback` | `true` if the first choice did not answer |
| `x-ratelimit-limit-requests`, `x-ratelimit-remaining-requests` | Requests per minute for this key, and how many are left |
| `x-ratelimit-reset-requests` | When the next place becomes free |
| `x-tomato-overhead-ms` | Time spent in the gateway before the answer began, without the provider's part |

## Limits and budgets

Each key has a limit of requests per minute. Each team can have a monthly budget in rupees and in tokens. Create a team with its own limits like this:

```bash
curl -X POST localhost:8080/api/eval/team -d '{"rpm": 5, "budget_inr": 10}'
```

A request over a limit gets a `429` with one of these codes:

| Code | Meaning | What to do |
|---|---|---|
| `rate_limit_exceeded` | Too many requests in the last 60 seconds | Wait for `Retry-After` |
| `budget_exceeded`, `token_budget_exceeded` | The budget is used up until next month, or held by requests that are still running | The message says which. `x-should-retry: false` tells the OpenAI SDK not to repeat it |

`GET /v1/usage` shows what the team has used this month:

```bash
curl localhost:8080/v1/usage -H "Authorization: Bearer $KEY"
```

All teams together can spend at most `PLATFORM_DAILY_BUDGET_INR` a day, which protects the provider accounts.

## Run it on a server

You need an Ubuntu server that you can reach with SSH as root or as a user with sudo, and a domain name that points to it.

```bash
cp .env.example .env                     # fill in the keys, a database password and the domain
deploy/setup.sh ubuntu@your-server         # installs Docker and opens ports 22, 80 and 443
scp .env ubuntu@your-server:/opt/tomato/.env
deploy/deploy.sh ubuntu@your-server        # run again to update
make verify URL=https://your-domain
```

## Feature status

| Feature | Status | Code | Check |
|---|---|---|---|
| OpenAI-compatible chat API with streaming and tool calls | Done | [gateway/](src/tomato/gateway) | [test_openai_sdk.py](tests/contract/test_openai_sdk.py) |
| Adapters for OpenAI, Anthropic, Gemini and Groq | Done | [providers/](src/tomato/gateway/providers) | [test_providers.py](tests/unit/test_providers.py) |
| API keys per team, live as soon as they are created | Done | [config_store.py](src/tomato/gateway/config_store.py) | [test_gateway.py](tests/integration/test_gateway.py) |
| Routing policies: cheapest, fastest, best quality | Done. Routes cannot be edited yet, because that needs the admin UI | [policy.py](src/tomato/gateway/routing/policy.py) | [test_policy.py](tests/unit/test_policy.py) |
| Retries and fallback to another provider | Done | [executor.py](src/tomato/gateway/routing/executor.py) | [test_routing.py](tests/integration/test_routing.py) |
| Circuit breaker per provider and model | Done | [breaker.py](src/tomato/gateway/routing/breaker.py) | [test_breaker.py](tests/integration/test_breaker.py) |
| Rate limits per key, budgets per team | Done. Limits are set when a team is created and cannot be edited yet, because that needs the admin UI | [limits/](src/tomato/gateway/limits) | [test_limits.py](tests/integration/test_limits.py) |
| Usage accounting that matches the providers' token counts | Done | [usage.py](src/tomato/gateway/usage.py) | [test_budgets.py](tests/integration/test_budgets.py) |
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
