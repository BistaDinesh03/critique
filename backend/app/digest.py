"""Pure builder that turns new feedback into weekly digest data.

This module must stay free of database, network, email, and settings imports so
that ``build_digest`` is trivially testable without any external state.
"""

from app.stats import calculate_stats


def _attr(obj, key):
    """Read ``key`` from either an object attribute or a dict key."""
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def build_digest(project, responses_after_cursor, earlier_distribution, cursor):
    """Build the digest payload for a project's new responses.

    Args:
        project: The project being summarized. Reads ``id`` and ``title``.
        responses_after_cursor: New responses for that project (``id > cursor``).
            Each has ``id``, ``clarity`` and ``would_use``.
        earlier_distribution: Result of ``calculate_stats()`` for responses with
            ``id <= cursor``.
        cursor: The previous highest response id.

    Returns:
        ``(digest_data, new_cursor)`` where ``digest_data`` is a plain
        JSON-serializable dict and ``new_cursor`` is the highest response id in
        the batch (or the input ``cursor`` when the batch is empty).
    """
    responses = list(responses_after_cursor or [])
    batch_stats = calculate_stats(responses)

    project_id = _attr(project, "id")
    project_title = _attr(project, "title")

    batch_confusing = batch_stats["clarity"]["confusing"]
    earlier_confusing = 0
    if earlier_distribution:
        try:
            earlier_confusing = earlier_distribution["clarity"]["confusing"]
        except (KeyError, TypeError):
            earlier_confusing = 0

    confusing_delta = round(batch_confusing - earlier_confusing, 1)

    if responses:
        new_cursor = max(_attr(r, "id") for r in responses)
    else:
        new_cursor = cursor

    digest_data = {
        "project_id": project_id,
        "project_title": project_title,
        "id": project_id,
        "title": project_title,
        "total": batch_stats["total"],
        "clarity": batch_stats["clarity"],
        "would_use": batch_stats["would_use"],
        "confusing_pct": batch_confusing,
        "batch_confusing_pct": batch_confusing,
        "earlier_confusing_pct": earlier_confusing,
        "confusing_delta": confusing_delta,
        "new_cursor": new_cursor,
    }

    return digest_data, new_cursor
