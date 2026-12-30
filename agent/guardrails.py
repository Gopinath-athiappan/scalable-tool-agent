"""Fixed rules that decide whether a tool call may run. No LLM is used here."""
import re
from datetime import date
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, create_model

from . import config

TYPES = {"string": str, "number": float, "integer": int, "boolean": bool, "array": list, "object": dict}


def build_model(schema: dict):
    """Turn a tool's stored input rules into a Pydantic model that can test values."""
    fields = {}
    required = schema.get("required", [])
    for name, rule in schema.get("properties", {}).items():
        kind: Any = Literal[tuple(rule["enum"])] if rule.get("enum") else TYPES.get(rule.get("type"), Any)
        limits = {"gt": rule.get("exclusiveMinimum"), "ge": rule.get("minimum"), "le": rule.get("maximum")}
        if kind is str:
            limits |= {"min_length": 1, "pattern": rule.get("pattern")}
        limits = {k: v for k, v in limits.items() if v is not None}
        if name in required:
            fields[name] = (kind, Field(**limits))
        else:
            fields[name] = (kind | None, Field(default=None, **limits))
    return create_model("Inputs", __config__=ConfigDict(extra="forbid"), **fields)


def money_in(value, key: str = "") -> list[float]:
    """Every amount in the inputs, however deep: {"amount": {"value": "20.00"}} -> [20.0]."""
    if isinstance(value, dict):
        return [a for k, v in value.items() for a in money_in(v, k)]
    if isinstance(value, list):
        return [a for v in value for a in money_in(v, key)]
    if key in ("amount", "value") and not isinstance(value, bool):
        try:
            return [float(value)]
        except (TypeError, ValueError):
            return []
    return []


CURRENCY_SIGNS = {"USD": r"\$|\busd\b|\bdollars?\b", "INR": r"₹|\binr\b|\brupees?\b|\brs\b",
                  "EUR": r"€|\beur\b|\beuros?\b", "GBP": r"£|\bgbp\b|\bpounds?\b"}


def numbers_in(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in re.findall(r"\d+(?:,\d+)*(?:\.\d+)?", text)}


def was_given(name: str, value, text: str) -> bool:
    """Is this value really in the chat, or did the LLM make it up?"""
    if isinstance(value, (int, float)):
        return abs(value) in numbers_in(text)
    if name == "currency" and value in CURRENCY_SIGNS:
        return bool(re.search(CURRENCY_SIGNS[value], text, re.I))
    return str(value).lower() in text.lower()


def unsupported_values(text: str, facts: str) -> list[str]:
    """Emails, IDs and numbers in a message to the user that are not in the facts it was written from."""
    known, low = numbers_in(facts), facts.lower()
    bad = [e for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]*\w", text) if e.lower() not in low]
    bad += [i for i in re.findall(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b", text) if re.search(r"\d", i) and i.lower() not in low]
    for sign, number in re.findall(r"([$₹€£]?)\s?(\d+(?:,\d+)*(?:\.\d+)?)", text):
        value = float(number.replace(",", ""))
        # Small whole numbers are often just wording, as in "3 days" or a numbered list.
        if value not in known and (sign or "." in number or value > 20):
            bad.append(sign + number)
    return bad


def check_inputs(tool: dict, args: dict, user_text: str = "", seen_text: str = "") -> tuple[dict, list[str], list[str], list[str]]:
    """Return (clean inputs, missing inputs, mistakes, blocked).

    mistakes: wrong format, so the LLM may correct it and try again.
    blocked: a broken money rule. The LLM must not "fix" an amount, so the request stops.

    user_text: everything the user typed. seen_text: that plus all tool results.
    """
    schema = tool["input_schema"]
    args = {k: v for k, v in args.items() if v not in (None, "")}
    missing = [f for f in schema.get("required", []) if f not in args]

    # The LLM may invent an email, amount or ID. Such values must appear in the chat,
    # so an invented one is treated as missing and the user is asked instead.
    for name, rule in schema.get("properties", {}).items():
        source = {"user": user_text, "chat": seen_text}.get(rule.get("must_come_from"))
        if source is not None and name in args and not was_given(name, args[name], source):
            args.pop(name)
            missing.append(name)

    mistakes, blocked, clean = [], [], {}
    try:
        clean = build_model(schema)(**args).model_dump(exclude_none=True)
    except ValidationError as error:
        for e in error.errors():
            field = str(e["loc"][0])
            if field not in missing:
                wrong_amount = field == "amount" and e["type"].startswith("greater_than")
                (blocked if wrong_amount else mistakes).append(f"{field}: {e['msg']}")

    amounts = money_in(clean)
    if sum(amounts) > config.MAX_AMOUNT:
        blocked.append(f"amount: above the limit of {config.MAX_AMOUNT}")
    if any(a <= 0 or round(a, 2) != a for a in amounts):
        blocked.append("amount: must be above 0, with at most 2 decimal places")
    if tool["name"] == "list_transactions" and clean:
        try:
            days = (date.fromisoformat(clean["end_date"]) - date.fromisoformat(clean["start_date"])).days
            if not 0 <= days <= 30:
                mistakes.append("dates: end must follow start, and cover at most 31 days")
        except ValueError:
            mistakes.append("dates: not a real calendar date")
    return clean, missing, mistakes, blocked


def is_no(answer: str) -> bool:
    """A plain refusal. 'No, send it to someone else' is a change, not a refusal."""
    return bool(re.fullmatch(
        r"\s*(n|no|nope|no thanks|no thank you|not now|stop|cancel|cancel it|cancel that|never ?mind|leave it|forget it|"
        r"don'?t|do not|don'?t do it|no,? cancel( it)?|never ?mind,? cancel( it)?)[.! ]*", answer.replace("’", "'"), re.I))


def is_yes(answer: str) -> bool:
    """Only a clear yes counts as approval. 'Yes, but make it $60' does not."""
    return bool(re.fullmatch(r"\s*(y|yes|ok|okay|sure|approve|approved|go ahead|yes please)[.! ]*", answer, re.I))
