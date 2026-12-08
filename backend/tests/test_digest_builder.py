import ast
import json
from pathlib import Path

from app.digest import build_digest
from app.stats import calculate_stats


class FakeResponse:
    def __init__(self, id, clarity, would_use):
        self.id = id
        self.clarity = clarity
        self.would_use = would_use


class FakeProject:
    def __init__(self, id, title):
        self.id = id
        self.title = title


PROJECT = FakeProject(7, "Pocket Planner")


def mixed_batch():
    return [
        FakeResponse(11, "very_clear", "yes"),
        FakeResponse(12, "mostly_clear", "maybe"),
        FakeResponse(13, "confusing", "no"),
        FakeResponse(14, "very_clear", "maybe"),
        FakeResponse(15, "confusing", "yes"),
        FakeResponse(16, "mostly_clear", "yes"),
    ]


def earlier_responses():
    return [
        FakeResponse(1, "confusing", "no"),
        FakeResponse(2, "very_clear", "yes"),
        FakeResponse(3, "very_clear", "yes"),
        FakeResponse(4, "mostly_clear", "maybe"),
        FakeResponse(5, "very_clear", "no"),
    ]


def test_mixed_batch_uses_calculate_stats_percentages():
    batch = mixed_batch()
    data, new_cursor = build_digest(PROJECT, batch, calculate_stats([]), 10)

    assert data["project_id"] == 7
    assert data["project_title"] == "Pocket Planner"
    assert data["total"] == 6
    assert data["clarity"] == {"very_clear": 33.3, "mostly_clear": 33.3, "confusing": 33.3}
    assert data["would_use"] == {"yes": 50.0, "maybe": 33.3, "no": 16.7}
    assert data["clarity"] == calculate_stats(batch)["clarity"]
    assert data["would_use"] == calculate_stats(batch)["would_use"]
    assert new_cursor == 16


def test_batch_and_earlier_confusing_percentages_and_delta():
    earlier = calculate_stats(earlier_responses())
    data, _ = build_digest(PROJECT, mixed_batch(), earlier, 5)

    assert data["batch_confusing_pct"] == 33.3
    assert data["earlier_confusing_pct"] == 20.0
    assert data["confusing_delta"] == 13.3


def test_confusing_delta_is_negative_when_the_batch_improves():
    batch = [FakeResponse(6, "very_clear", "yes"), FakeResponse(7, "mostly_clear", "yes")]
    earlier = calculate_stats(earlier_responses())
    data, _ = build_digest(PROJECT, batch, earlier, 5)

    assert data["batch_confusing_pct"] == 0
    assert data["confusing_delta"] == -20.0


def test_cursor_advances_to_highest_id_not_last_item():
    batch = [
        FakeResponse(42, "very_clear", "yes"),
        FakeResponse(17, "confusing", "no"),
        FakeResponse(30, "mostly_clear", "maybe"),
    ]
    data, new_cursor = build_digest(PROJECT, batch, calculate_stats([]), 9)

    assert new_cursor == 42
    assert data["new_cursor"] == 42


def test_empty_batch_keeps_cursor_and_reports_zero_total():
    earlier = calculate_stats(earlier_responses())
    data, new_cursor = build_digest(PROJECT, [], earlier, 5)

    assert new_cursor == 5
    assert data["new_cursor"] == 5
    assert data["total"] == 0
    assert data["batch_confusing_pct"] == 0
    assert data["earlier_confusing_pct"] == 20.0


def test_same_inputs_give_same_output_and_do_not_mutate_inputs():
    batch = mixed_batch()
    earlier = calculate_stats(earlier_responses())
    earlier_before = json.dumps(earlier, sort_keys=True)
    ids_before = [r.id for r in batch]

    first = build_digest(PROJECT, batch, earlier, 5)
    second = build_digest(PROJECT, batch, earlier, 5)

    assert first == second
    assert json.dumps(earlier, sort_keys=True) == earlier_before
    assert [r.id for r in batch] == ids_before


def test_digest_data_is_json_serializable():
    data, _ = build_digest(PROJECT, mixed_batch(), calculate_stats(earlier_responses()), 5)

    assert json.loads(json.dumps(data)) == data


def test_builder_imports_no_database_network_email_or_settings_modules():
    source = Path(__file__).resolve().parent.parent / "app" / "digest.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")

    assert imported == {"app.stats"}
