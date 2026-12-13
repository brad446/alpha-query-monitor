"""Stall exit for the verification loop.

A loop records what it saw. The same observation twice, or three
failed attempts, stops the loop so the next step is a human.
"""

from __future__ import annotations

MAX_ATTEMPTS = 3

STATE_KEYS = (
    "goal",
    "attempt",
    "max_attempts",
    "dead_ends",
    "last_saw",
    "fence",
)


def fresh_state(goal: str = "") -> dict:
    return {
        "goal": goal,
        "attempt": 0,
        "max_attempts": MAX_ATTEMPTS,
        "dead_ends": [],
        "last_saw": None,
        "fence": "",
    }


def validate_state(state: object) -> list[str]:
    """Return schema errors. An empty list means the state is usable."""
    if not isinstance(state, dict):
        return ["state is not a JSON object"]
    errors: list[str] = []
    missing = [key for key in STATE_KEYS if key not in state]
    extra = sorted(set(state) - set(STATE_KEYS))
    if missing:
        errors.append("missing keys: " + ", ".join(missing))
    if extra:
        errors.append("unexpected keys: " + ", ".join(extra))
    if errors:
        return errors

    if not isinstance(state["goal"], str):
        errors.append("goal is not a string")
    if type(state["attempt"]) is not int or isinstance(state["attempt"], bool):
        errors.append("attempt is not an integer")
    if state.get("max_attempts") != MAX_ATTEMPTS:
        errors.append(f"max_attempts is {state.get('max_attempts')!r}, expected {MAX_ATTEMPTS}")
    dead_ends = state["dead_ends"]
    if not isinstance(dead_ends, list) or not all(isinstance(item, str) for item in dead_ends):
        errors.append("dead_ends is not a list of strings")
        return errors
    if len(dead_ends) != len(set(dead_ends)):
        errors.append("dead_ends contains a duplicate SAW")
    if isinstance(state["attempt"], int) and not isinstance(state["attempt"], bool):
        if state["attempt"] != len(dead_ends):
            errors.append(
                f"attempt is {state['attempt']} but dead_ends has {len(dead_ends)} entries"
            )
        if state["attempt"] < 0 or state["attempt"] > MAX_ATTEMPTS:
            errors.append(f"attempt {state['attempt']} is outside 0..{MAX_ATTEMPTS}")
    last_saw = state["last_saw"]
    if last_saw is not None and not isinstance(last_saw, str):
        errors.append("last_saw is not a string or null")
    elif isinstance(state["attempt"], int) and not isinstance(state["attempt"], bool):
        if state["attempt"] == 0 and last_saw is not None:
            errors.append("last_saw is set before any attempt")
        if state["attempt"] > 0 and last_saw != dead_ends[-1]:
            errors.append("last_saw does not match the latest dead end")
    if not isinstance(state["fence"], str):
        errors.append("fence is not a string")
    return errors


def step(state: dict, *, passed: bool, saw: str, fence: str = "") -> tuple[str, dict]:
    """Return ('pass' | 'continue' | 'stall', new_state). Does not mutate state."""
    errors = validate_state(state)
    if errors:
        raise ValueError("; ".join(errors))
    nxt = {
        "goal": state["goal"],
        "attempt": state["attempt"],
        "max_attempts": MAX_ATTEMPTS,
        "dead_ends": list(state["dead_ends"]),
        "last_saw": state["last_saw"],
        "fence": fence or state["fence"],
    }
    if passed:
        return "pass", nxt
    observed = saw.strip() or "(no evidence)"
    if nxt["attempt"] >= MAX_ATTEMPTS or observed in nxt["dead_ends"]:
        return "stall", nxt
    nxt["dead_ends"].append(observed)
    nxt["attempt"] += 1
    nxt["last_saw"] = observed
    if nxt["attempt"] >= MAX_ATTEMPTS:
        return "stall", nxt
    return "continue", nxt
