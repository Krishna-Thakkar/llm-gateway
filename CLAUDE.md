# Tomato AI Platform

An OpenAI-compatible LLM gateway with routing, fallbacks, budgets, semantic caching, guardrails, a prompt registry, evals and tracing.

- `docs/SPEC.md`: what we build, and the checks for each feature. Read the relevant section before starting work.
- `ARCHITECTURE.md`: how it is built and why.

## Commands

Keep this list current as targets are added to the `Makefile`.

- `make dev`: start everything locally with mock providers
- `make test`: unit and integration tests
- `make e2e`: browser tests of the admin UI and an update under load, after `make dev`
- `make lint`: ruff and TypeScript checks
- `make types`: generate the TypeScript types of the admin API
- `make model`: download the embedding model of the semantic cache
- `make seed URL=<url>`: create demo teams and send requests as them
- `make load`: load test scenarios
- `make verify URL=<url>`: run the live checks against a deployment

## Architecture rules

- The gateway never queries Postgres. The hot path uses memory and Redis only.
- Before the provider call, a normal request makes at most two Redis round trips. A config miss may add one.
- Work the caller does not need happens after the last byte is sent.
- No blocking calls on the event loop. Anything that uses the CPU for more than a few milliseconds runs in a thread pool.
- Use plain ASGI middleware, not `BaseHTTPMiddleware`.
- Raw PII never reaches a provider, a log line, a trace or an exception message.
- Money is a whole number of micro-rupees. Never use floats for money.
- Every timeout, limit and threshold is a named setting with a default.

## Code style

- Python 3.13 with type hints everywhere. FastAPI for services, Pydantic for data that crosses a boundary, plain dicts for stream chunks.
- Every file starts with a docstring that says what the file is for.
- Every function and class has a docstring of 1 to 3 lines in simple English. Say what it does and anything surprising. Do not repeat the signature.
- Comments explain why, not what. Delete any comment the code already makes clear.
- Write the simplest thing that meets the spec. No base class with one child, no wrapper that only forwards, no option nobody sets, no code for later.
- Split a file when it holds two separate ideas, not because of its length.
- Catch only the errors you can handle. Never hide one.
- Names use the words from the spec: route, candidate, attempt, admission, settlement.

## Writing

- Code, comments, commits and docs describe the system and what it does. They never mention the conversation, request or task that led to them.
- README and docs use short, plain sentences. No emoji, no slogans, and no words like "robust", "seamless" or "blazing fast".
- Every number in the docs comes from a script in this repository. If it was not measured, leave it out.
- Feature status is honest. If something is partial, say what is missing.

## Tests

- Write the failing test first for routing, limits, money, guardrails and cache matching.
- Use real Redis and Postgres in integration tests, and `mockllm` for providers.
- A feature is done when its checks in the spec pass and you have seen the output. For UI work, open the page in a browser and look at it.
- Never weaken a test to make it pass.

## Git

- One commit per working change, straight to `main`, with tests passing.
- The message is one plain sentence in lower case, under 72 characters, with no prefix, body or trailers. Examples:
  - `add streaming chat completions for openai-compatible providers`
  - `open the circuit breaker after repeated provider failures`
- Never rewrite pushed history or change commit dates.
- Never commit `.env`, keys, or anything in `private/`.

## Dependencies

- Check current docs before using a library or provider API. Do not rely on memory for model names, prices or SDK signatures.
- Add a dependency only if it replaces a meaningful amount of code. Pin versions in the lock file.
