---
name: add-provider
description: Add an LLM provider or a model to the gateway. Use when a new provider, a new model or a changed price has to be supported.
---

# Add a provider or a model

A model needs only step 2 and 6. A provider needs all of them.

1. **Read the current docs of the provider.** Do not rely on memory. Note the address of the chat API, model IDs, prices for input, cached input and output, the largest prompt, how usage arrives in a stream, which reasoning settings exist, and what is refused (`temperature`, `stop`, tools together with a JSON schema). Confirm the model IDs with the provider's models endpoint.
2. **Catalog.** Add a `Model` with its prices to `src/tomato/control/catalog.py`. Models are added to a database only if they are missing. A changed price of a known model therefore also needs a migration that inserts a row into `model_prices` with a new `effective_from`. The old row stays, because old traces were charged with it.
3. **Settings.** Add `<name>_api_key` to `src/tomato/shared/settings.py`, and the variable to `.env.example` and to the gateway in `deploy/compose.yml`. No other service gets the key.
4. **Adapter.** Add the address to `URLS` in `src/tomato/gateway/providers/registry.py`. If the provider speaks the OpenAI format, `openai_compatible.py` is enough, and each difference becomes a request default in the catalog or a small step in that adapter. A provider with its own format gets its own adapter with `complete` and `stream`, like `anthropic.py`.
5. **Mock.** Teach `src/tomato/mockllm/app.py` the quirks that were found: what the provider refuses, and what its stream looks like. A quirk that is not in the mock is not tested.
6. **Tests.** Write a failing unit test for each quirk first (`tests/unit/test_providers.py`). The contract tests run the OpenAI SDK against every provider without a change.
7. **Prove it.** Run `make test`, then `make dev` and `make verify URL=http://localhost:8080`. Then run the live checks once with the real provider, because only the real one shows the quirk that nobody wrote down.
8. **Docs.** Add each difference to the table in `ARCHITECTURE.md` section 4 and in `docs/SPEC.md` section 4.1.

Never print a provider key, and never put one into a test.
