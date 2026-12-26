"""A/B tests: some conversations get another model or another version of a prompt."""

import hashlib
from typing import Any

from tomato.shared.config import Catalog, Route, Variant


def choose_variant(
    request: dict[str, Any], route: Route, catalog: Catalog, team_id: str, conversation: str
) -> Variant | None:
    """The variant for a conversation, or None if the request is not part of a test.

    The choice is computed and not stored, so every worker gives a conversation the same variant.
    """
    test = route.ab
    if test is None or request["model"] in catalog.models:
        return None
    if test.prompt:
        prompt = request.get("prompt") or {}
        open_version = prompt.get("version") in (None, "production")
        if prompt.get("name") != test.prompt or not open_version:
            return None
    # The names of the team and the route make the groups of two tests independent.
    digest = hashlib.sha256(f"{team_id}/{route.name}/{conversation}".encode()).digest()
    point = int.from_bytes(digest) % sum(variant.weight for variant in test.variants)
    for variant in test.variants:
        point -= variant.weight
        if point < 0:
            break
    return variant


def apply_variant(request: dict[str, Any], variant: Variant) -> None:
    """Ask for what the variant stands for, as if the caller had named it.

    The cache and the order of the models follow from the request, so nothing else has to know.
    """
    if variant.model:
        request["model"] = variant.model
    if variant.prompt_version:
        request["prompt"] = request["prompt"] | {"version": variant.prompt_version}
