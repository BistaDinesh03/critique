"""static/analytics.js resends a failed event a bounded number of times.

A 503 (the server could not store the event) or a request that got no answer is
retried twice with the same event_key, so the server stores it once.

A 429 is different: it means this client is part of the load the limiter is
absorbing. One retry is still safe because the event_key makes the write
idempotent, but it waits longer (honouring Retry-After within a cap) and is
never repeated, so a throttled client never turns into a retry storm.
"""

import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ANALYTICS_JS = Path(__file__).resolve().parents[2] / "static" / "analytics.js"
EVENTS_JS = Path(__file__).resolve().parents[2] / "static" / "analytics_events.js"

pytestmark = [
    pytest.mark.frontend_render,
    pytest.mark.skipif(
        shutil.which("node") is None,
        reason="node is required to run the frontend rendering harness",
    ),
]

# Each fetch takes the next scripted outcome: a status code, an object with a
# status and headers, or "network" for a request that never got an answer.
# Timers run at once and record their delay.
HARNESS = """
const fs = require('node:fs');
const vm = require('node:vm');
const outcomes = JSON.parse(process.argv[2]);
const callOptions = process.argv[5] ? JSON.parse(process.argv[5]) : undefined;
const requests = [], delays = [];
function headerReader(headers) {
    if (!headers) return function () { return null; };
    return function (name) {
        const key = Object.keys(headers).find(
            (headerName) => headerName.toLowerCase() === String(name).toLowerCase()
        );
        return key ? headers[key] : null;
    };
}
const sandbox = {
    window: { location: new URL('/discover', 'https://example.com') },
    Math,
    fetch(url) {
        requests.push(url);
        const next = outcomes.length > 1 ? outcomes.shift() : outcomes[0];
        if (next === 'network') {
            return Promise.reject(new TypeError('Failed to fetch'));
        }
        if (next && typeof next === 'object') {
            return Promise.resolve({ status: next.status, headers: { get: headerReader(next.headers) } });
        }
        return Promise.resolve({ status: next });
    },
    setTimeout(fn, ms) { delays.push(ms); setTimeout(fn, 0); },
};
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
sandbox.window.CritiqueAnalytics.trackEvent(process.argv[4], null, callOptions);
setTimeout(() => process.stdout.write(JSON.stringify({ requests, delays })), 100);
"""


def run(outcomes, event_name="feedback_submit", options=None):
    proc = subprocess.run(
        [
            "node",
            "-e",
            HARNESS,
            str(ANALYTICS_JS),
            json.dumps(outcomes),
            str(EVENTS_JS),
            event_name,
            json.dumps(options) if options is not None else "",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"analytics harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    keys = [parse_qs(urlsplit(url).query)["event_key"][0] for url in result["requests"]]
    return len(result["requests"]), set(keys), result["delays"], result["requests"]


@pytest.mark.parametrize(
    ("outcomes", "sent", "delays"),
    [
        ([200], 1, []),
        ([503, 200], 2, [1000]),
        (["network", 200], 2, [1000]),
        ([503], 3, [1000, 4000]),  # gives up after two retries
        (["network"], 3, [1000, 4000]),
        ([400], 1, []),  # the caller's mistake: sending it again cannot help
        ([429], 2, [5000]),  # rate limited: exactly one, longer-delay retry
        ([429, 200], 2, [5000]),
        ([429, 429], 2, [5000]),  # a second 429 is never retried again
        ([{"status": 429, "headers": {"Retry-After": "2"}}], 2, [2000]),
        ([{"status": 429, "headers": {"Retry-After": "120"}}], 2, [15000]),
    ],
)
def test_a_failed_event_is_retried_with_the_same_key_a_bounded_number_of_times(outcomes, sent, delays):
    count, keys, waited, _ = run(outcomes)
    assert count == sent
    assert len(keys) == 1  # every attempt is the same event
    assert waited == delays


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"requestId": "req-abc-123"}, "request_id=req-abc-123"),
        ({"requestId": "a" * 64}, "request_id=" + "a" * 64),
        ({"requestId": "bad id with spaces"}, None),
        ({"requestId": "semi;colon"}, None),
        ({"requestId": ""}, None),
        (None, None),
    ],
)
def test_a_valid_request_id_is_forwarded_for_log_correlation(options, expected):
    _, _, _, urls = run([200], options=options)
    query = parse_qs(urlsplit(urls[0]).query)
    if expected is None:
        assert "request_id" not in query
    else:
        assert query["request_id"] == [expected.split("=", 1)[1]]


def test_request_id_is_forwarded_on_a_retry_too():
    """Every attempt keeps the correlation id, not just the first one."""
    _, _, _, urls = run([503, 200], options={"requestId": "req-retry-1"})
    assert len(urls) == 2
    for url in urls:
        assert parse_qs(urlsplit(url).query)["request_id"] == ["req-retry-1"]
