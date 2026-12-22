from typing import Dict


def _get_value(response, key):
    """Read a response field from either a dictionary or an object."""
    if isinstance(response, dict):
        return response.get(key)
    return getattr(response, key, None)


def calculate_stats_from_counts(
    total: int,
    clarity_counts: Dict[str, int],
    would_use_counts: Dict[str, int],
) -> Dict:
    """Build the stats percentage payload from pre-aggregated counts."""
    normalized_clarity = {
        "very_clear": int(clarity_counts.get("very_clear") or 0),
        "mostly_clear": int(clarity_counts.get("mostly_clear") or 0),
        "confusing": int(clarity_counts.get("confusing") or 0),
    }
    normalized_would_use = {
        "yes": int(would_use_counts.get("yes") or 0),
        "maybe": int(would_use_counts.get("maybe") or 0),
        "no": int(would_use_counts.get("no") or 0),
    }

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

    clarity_pcts = {
        key: round((count / total) * 100, 1)
        for key, count in normalized_clarity.items()
    }
    would_use_pcts = {
        key: round((count / total) * 100, 1)
        for key, count in normalized_would_use.items()
    }

    return {
        "total": total,
        "clarity": clarity_pcts,
        "would_use": would_use_pcts,
    }


def calculate_stats(responses: list) -> Dict:
    """Calculate aggregated statistics from dictionary or object responses.

    Missing or unexpected values are ignored, while the total denominator
    remains the number of supplied responses to preserve existing behavior.
    """
    total = len(responses)

    if total == 0:
        return calculate_stats_from_counts(0, {}, {})

    clarity_counts = {"very_clear": 0, "mostly_clear": 0, "confusing": 0}
    would_use_counts = {"yes": 0, "maybe": 0, "no": 0}

    for response in responses:
        clarity = _get_value(response, "clarity")
        would_use = _get_value(response, "would_use")

        if clarity in clarity_counts:
            clarity_counts[clarity] += 1
        if would_use in would_use_counts:
            would_use_counts[would_use] += 1

    return calculate_stats_from_counts(total, clarity_counts, would_use_counts)
