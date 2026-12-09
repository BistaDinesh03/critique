from typing import Dict


def _get_value(response, key):
    """Read a response field from either a dictionary or an object."""
    if isinstance(response, dict):
        return response.get(key)
    return getattr(response, key, None)


def calculate_stats(responses: list) -> Dict:
    """Calculate aggregated statistics from dictionary or object responses.

    Missing or unexpected values are ignored, while the total denominator
    remains the number of supplied responses to preserve existing behavior.
    """
    total = len(responses)

    if total == 0:
        return {
            "total": 0,
            "clarity": {
                "very_clear": 0,
                "mostly_clear": 0,
                "confusing": 0,
            },
            "would_use": {
                "yes": 0,
                "maybe": 0,
                "no": 0,
            },
        }

    clarity_counts = {"very_clear": 0, "mostly_clear": 0, "confusing": 0}
    would_use_counts = {"yes": 0, "maybe": 0, "no": 0}

    for response in responses:
        clarity = _get_value(response, "clarity")
        would_use = _get_value(response, "would_use")

        if clarity in clarity_counts:
            clarity_counts[clarity] += 1
        if would_use in would_use_counts:
            would_use_counts[would_use] += 1

    clarity_pcts = {
        key: round((count / total) * 100, 1)
        for key, count in clarity_counts.items()
    }
    would_use_pcts = {
        key: round((count / total) * 100, 1)
        for key, count in would_use_counts.items()
    }

    return {
        "total": total,
        "clarity": clarity_pcts,
        "would_use": would_use_pcts,
    }
