from app.digest import build_digest


def test_build_digest_accepts_dictionary_responses_end_to_end():
    project = {"id": 42, "title": "Dictionary response project"}
    responses = [
        {"id": 11, "clarity": "very_clear", "would_use": "yes"},
        {"id": 12, "clarity": "confusing", "would_use": "maybe"},
    ]
    earlier_distribution = {
        "total": 2,
        "clarity": {
            "very_clear": 50.0,
            "mostly_clear": 50.0,
            "confusing": 0.0,
        },
        "would_use": {"yes": 50.0, "maybe": 50.0, "no": 0.0},
    }

    digest_data, new_cursor = build_digest(
        project, responses, earlier_distribution, cursor=10
    )

    assert new_cursor == 12
    assert digest_data["new_cursor"] == 12
    assert digest_data["project_id"] == 42
    assert digest_data["project_title"] == "Dictionary response project"
    assert digest_data["total"] == 2
    assert digest_data["clarity"]["very_clear"] == 50.0
    assert digest_data["clarity"]["confusing"] == 50.0
    assert digest_data["would_use"]["yes"] == 50.0
    assert digest_data["would_use"]["maybe"] == 50.0
