"""static/analytics.js sends a failed event again, a bounded number of times (#272).

A 503 (the server could not store the event) or a request that got no answer is
retried with the same event_key, so the server stores it once; anything else is
not retried.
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

# Each fetch takes the next scripted outcome: a status code, or "network" for a
# request that never got an answer. Timers run at once and record their delay.
HARNESS = """
const fs = require('node:fs');
const vm = require('node:vm');
const outcomes = JSON.parse(process.argv[2]);
const requests = [], delays = [];
const sandbox = {
    window: { location: new URL('/discover', 'https://example.com') },
    Math,
    fetch(url) {
        requests.push(url);
        const next = outcomes.length > 1 ? outcomes.shift() : outcomes[0];
        return next === 'network' ? Promise.reject(new TypeError('Failed to fetch'))
                                  : Promise.resolve({ status: next });
    },
    setTimeout(fn, ms) { delays.push(ms); setTimeout(fn, 0); },
};
vm.runInNewContext(fs.readFileSync(process.argv[3], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
sandbox.window.CritiqueAnalytics.trackEvent(process.argv[4], null);
setTimeout(() => process.stdout.write(JSON.stringify({ requests, delays })), 100);
"""


def run(outcomes, event_name="feedback_submit"):
    proc = subprocess.run(
        ["node", "-e", HARNESS, str(ANALYTICS_JS), json.dumps(outcomes), str(EVENTS_JS), event_name],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"analytics harness crashed:\n{proc.stderr}"
    result = json.loads(proc.stdout)
    keys = [parse_qs(urlsplit(url).query)["event_key"][0] for url in result["requests"]]
    return len(result["requests"]), set(keys), result["delays"]


@pytest.mark.parametrize(
    ("outcomes", "sent", "delays"),
    [
        ([200], 1, []),
        ([503, 200], 2, [1000]),
        (["network", 200], 2, [1000]),
        ([503], 3, [1000, 4000]),  # gives up after two retries
        (["network"], 3, [1000, 4000]),
        ([400], 1, []),  # the caller's mistake: sending it again cannot help
        ([429], 1, []),  # rate limited: retrying adds to the load
    ],
)
def test_a_failed_event_is_retried_with_the_same_key_a_bounded_number_of_times(outcomes, sent, delays):
    count, keys, waited = run(outcomes)
    assert count == sent
    assert len(keys) == 1  # every attempt is the same event
    assert waited == delays
