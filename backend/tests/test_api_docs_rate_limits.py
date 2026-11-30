"""Guard the `### Rate limits` summary table in docs/api.md against drift from RATE_LIMITS."""

from __future__ import annotations

import re
from pathlib import Path

from app.rate_limit import RATE_LIMITS

API_DOC = Path(__file__).resolve().parents[2] / "docs" / "api.md"


def documented_buckets() -> dict[str, tuple[int, int]]:
    text = API_DOC.read_text(encoding="utf-8")
    section = text.split("### Rate limits", 1)[1].split("\n## ", 1)[0]
    lines = section.splitlines()
    header = next(i for i, line in enumerate(lines) if line.strip().startswith("| Key | Limit"))
    buckets = {}
    for line in lines[header + 2:]:  # skip the header and its |---|---| separator
        if not line.lstrip().startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        key = re.match(r"`([^`]+)`", cells[0])
        limit = re.fullmatch(r"(\d+) requests / (\d+) (s|min)", cells[1])
        if key and limit:
            count, amount, unit = limit.groups()
            buckets[key.group(1)] = (int(count), int(amount) * (1 if unit == "s" else 60))
    return buckets


def test_documented_rate_limit_keys_match_config():
    documented = set(documented_buckets())
    assert documented == set(RATE_LIMITS)


def test_documented_rate_limit_values_match_config():
    documented = documented_buckets()
    for key, config in RATE_LIMITS.items():
        assert documented[key] == (config["max_requests"], config["window"]), key
