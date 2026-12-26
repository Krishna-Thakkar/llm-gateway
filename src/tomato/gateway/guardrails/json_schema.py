"""Checks that an answer has the shape the caller asked for, whatever the provider promised."""

from typing import Any

import jsonschema_rs
import orjson

from tomato.shared.errors import ApiError

# Enough for the model to see what is wrong, without repeating a long answer many times.
MAX_PROBLEMS = 5
MAX_PROBLEM_LENGTH = 300

REPAIR_PROMPT = """Your last answer does not match the JSON schema that was asked for.

Problems:
{problems}

Reply with the corrected JSON and nothing else."""


def create_validator(request: dict[str, Any]) -> jsonschema_rs.Validator | None:
    """The check for a request's answer, or None if the request sets no schema.

    A caller's schema is not trusted. It cannot make the gateway fetch anything, and its patterns
    run on an engine that never takes longer than the text is long.
    """
    response_format = request.get("response_format") or {}
    if response_format.get("type") != "json_schema":
        return None
    try:
        return jsonschema_rs.validator_for(
            response_format["json_schema"]["schema"],
            offline=True,
            pattern_options=jsonschema_rs.RegexOptions(),
        )
    except ValueError as error:
        field = "response_format.json_schema.schema"
        message = f"{field}: This is not a valid JSON schema, or it uses a reference to another one"
        raise ApiError(400, message, "invalid_value", field) from error


def find_problems(validator: jsonschema_rs.Validator, message: dict[str, Any]) -> list[str]:
    """What is wrong with an answer. A tool call or a refusal is not an answer yet."""
    if message.get("tool_calls") or message.get("refusal"):
        return []
    try:
        answer = orjson.loads(message.get("content") or "")
    except orjson.JSONDecodeError:
        return ["The answer is not valid JSON"]
    problems = []
    for error in validator.iter_errors(answer):
        place = "/".join(str(part) for part in error.instance_path) or "the whole answer"
        problems.append(f"{place}: {error.message}"[:MAX_PROBLEM_LENGTH])
        if len(problems) == MAX_PROBLEMS:
            break
    return problems


def repair_request(
    request: dict[str, Any], message: dict[str, Any], problems: list[str]
) -> dict[str, Any]:
    """The same request, followed by the wrong answer and what is wrong with it."""
    instruction = REPAIR_PROMPT.format(problems="\n".join(f"- {problem}" for problem in problems))
    return request | {
        "messages": [
            *request["messages"],
            # Some providers refuse an empty message.
            {"role": "assistant", "content": message.get("content") or "(empty)"},
            {"role": "user", "content": instruction},
        ]
    }
