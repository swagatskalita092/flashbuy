"""One plain sentence about a waiting-room ticket. No language model.

A ticket is in one of four states, and each has one right sentence. An earlier
version asked a model to phrase it, which could only add mistakes: it could
turn "position 41" into "41 minutes".
"""

from __future__ import annotations


def explain_ticket_status(status: dict) -> str:
    # get_ticket_status reports an expired token as not admitted, so check this first.
    if status.get("admission_expired"):
        return "Your time to check out has run out. Join the waiting room again to get a new place."
    if status.get("admitted") and status.get("admission_token"):
        return "You can check out now."
    if status.get("position") is not None:
        return f"You are waiting at position {status['position']}. A waiting time is not available."
    return "The status of this ticket could not be determined."
