"""Creates an adapter for every provider in use."""

import aiohttp

from tomato.gateway.providers.anthropic import AnthropicAdapter
from tomato.gateway.providers.base import Adapter, Endpoint, HttpClient
from tomato.gateway.providers.openai_compatible import OpenAICompatibleAdapter
from tomato.shared.settings import Settings

URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
}


def create_adapters(session: aiohttp.ClientSession, settings: Settings) -> dict[str, Adapter]:
    """Return adapters by provider name. A provider without a key is an error at startup."""
    http = HttpClient(session, settings)
    return {name: create_adapter(name, http, settings) for name in settings.provider_names}


def create_adapter(name: str, http: HttpClient, settings: Settings) -> Adapter:
    """Create one adapter, aimed at the mock service if that is switched on."""
    url = URLS[name]
    key = getattr(settings, f"{name}_api_key").get_secret_value().strip()
    if settings.mock_providers_url:
        path = "messages" if name == "anthropic" else "chat/completions"
        url = f"{settings.mock_providers_url}/{name}/{path}"
    elif not key:
        raise ValueError(
            f"{name.upper()}_API_KEY is missing. Set it or remove {name} from PROVIDERS"
        )
    if name == "anthropic":
        endpoint = Endpoint(url, {"x-api-key": key, "anthropic-version": "2023-06-01"})
        return AnthropicAdapter(http, endpoint, settings.default_max_output_tokens)
    return OpenAICompatibleAdapter(http, Endpoint(url, {"authorization": f"Bearer {key}"}))
