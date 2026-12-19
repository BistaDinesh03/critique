import ast
import json
import re
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]

# Directories holding the client-side analytics call sites.
FRONTEND_DIRS = ("frontend", "static")

# trackEvent / trackAuthEvent / trackSubmitEvent / safeTrack take the event
# name as their first argument. static/share.js wraps them in a local track()
# helper, so it is included too — otherwise every share_* call site would slip
# past this check.
TRACK_CALL = re.compile(
    r"\b(?:trackEvent|trackAuthEvent|trackSubmitEvent|safeTrack|track)\s*\(\s*(['\"])([a-z0-9_]+)\1"
)


def _backend_assignment(name):
    """Read a named event-classification set out of the route module."""
    backend_source = (ROOT / "backend/app/routes_analytics.py").read_text(
        encoding="utf-8-sig")
    events_assignment = next(
        (
            node.value
            for node in ast.parse(backend_source).body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
        ),
        None,
    )
    assert events_assignment is not None, f"Backend {name} declaration is missing"
    return set(ast.literal_eval(events_assignment))


def _backend_events():
    """Read the public client-trackable allowlist from the route module."""
    return _backend_assignment("CLIENT_TRACKABLE_EVENTS")


def _server_authoritative_events():
    """Read the server-only event classification from the route module."""
    return _backend_assignment("SERVER_AUTHORITATIVE_EVENTS")


def _frontend_events():
    """Read the generated client-side allowlist out of static/analytics_events.js."""
    frontend_source = (ROOT / "static/analytics_events.js").read_text(
        encoding="utf-8")
    prefix = "window.CRITIQUE_VALID_ANALYTICS_EVENTS = "
    assert frontend_source.startswith(prefix), (
        "Generated frontend allowlist is missing")
    return set(json.loads(frontend_source[len(prefix):].strip().removesuffix(";")))


def test_generated_frontend_allowlist_matches_backend_exactly():
    """static/analytics_events.js is generated from the client allowlist.

    Keeping the generated file byte-for-byte reproducible means a new event
    cannot be added on one side only, and the browser can never silently drop
    an event the server would accept.
    """
    backend_events = _backend_events()
    expected_content = (
        "window.CRITIQUE_VALID_ANALYTICS_EVENTS = "
        + json.dumps(sorted(backend_events), indent=4)
        + ";\n"
    )
    actual_content = (ROOT / "static/analytics_events.js").read_text(
        encoding="utf-8")
    assert actual_content == expected_content, (
        "static/analytics_events.js is stale: regenerate it from "
        "backend/app/routes_analytics.py CLIENT_TRACKABLE_EVENTS")


def test_client_and_server_event_classifications_are_disjoint_and_complete():
    client_events = _backend_events()
    server_events = _server_authoritative_events()

    assert client_events, "Client-trackable event set is empty"
    assert server_events, "Server-authoritative event set is empty"
    assert client_events.isdisjoint(server_events), (
        "Events cannot be both client-trackable and server-authoritative: "
        f"{sorted(client_events & server_events)}"
    )
    assert len(client_events) == 38
    assert len(server_events) == 13
    assert len(client_events | server_events) == 51


def test_client_allowlist_contains_no_server_authoritative_events():
    client_events = _backend_events()
    frontend_events = _frontend_events()
    server_events = _server_authoritative_events()

    assert frontend_events == client_events
    assert frontend_events.isdisjoint(server_events)
    assert not (client_events & server_events)


def test_server_authoritative_set_is_exactly_the_trusted_outcomes():
    assert _server_authoritative_events() == {
        "account_created",
        "email_link_expired",
        "email_link_failed",
        "email_link_invalid",
        "email_link_opened",
        "feedback_notification_failed",
        "feedback_notification_queued",
        "feedback_notification_sent",
        "first_feedback_received",
        "login_succeeded",
        "maker_feedback_viewed",
        "maker_returned_to_feedback",
        "project_published",
    }


def _fired_events():
    """
    Map every literal event name actually fired by the client to where it fires

    Event names built at runtime (``trackPageView`` picks page_view /
    discover_view / project_view from the current URL) are not literals at the
    call site and cannot be recovered here; everything written as a string
    literal can, and that is the case this check exists for.
    """
    fired = defaultdict(list)
    for directory in FRONTEND_DIRS:
        for path in sorted((ROOT / directory).rglob("*")):
            if path.suffix not in (".js", ".html"):
                continue
            source = path.read_text(encoding="utf-8-sig", errors="replace")
            for match in TRACK_CALL.finditer(source):
                line = source[:match.start()].count("\n") + 1
                fired[match.group(2)].append(f"{path.relative_to(ROOT).as_posix()}:{line}")
    return fired


def test_frontend_and_backend_analytics_events_match():
    backend_events = _backend_events()
    frontend_events = _frontend_events()

    assert backend_events == frontend_events, (
        f"Backend-only analytics events: {sorted(backend_events - frontend_events)}; "
        f"frontend-only analytics events: {sorted(frontend_events - backend_events)}"
    )


def test_fired_events_are_in_the_client_allowlist():
    """
    Regression test for the direction the list comparison cannot see

    A list-vs-list test passes when both lists agree to omit a name, so a call
    site firing an event nobody allowlisted went unnoticed and every such event
    was dropped twice: once by the client guard (the request never leaves the
    browser) and once by the server with a 400. Comparing against what the
    client actually fires is what catches it.
    """
    backend_events = _backend_events()
    fired = _fired_events()

    assert fired, "No analytics call site found - the scanner is broken, not the code"

    invalid = sorted(name for name in fired if name not in backend_events)
    assert not invalid, (
        "These events are fired by the client but absent from the public "
        "client allowlist (backend/app/routes_analytics.py "
        "CLIENT_TRACKABLE_EVENTS), so they are discarded instead of recorded: "
        + "; ".join(f"{name} at {', '.join(fired[name])}" for name in invalid)
    )


def test_track_requests_survive_a_navigating_click():
    """Analytics fired on a link that leaves the page must not be cancelled.

    The GitHub choice fires auth_method_selected_github and login_started in
    the same click, then the browser follows the link to github.com. Without
    ``keepalive`` the in-flight POSTs can be cancelled by that navigation,
    which makes the two paired counts disagree for reasons the data cannot
    show.
    """
    source = (ROOT / "static/analytics.js").read_text(encoding="utf-8-sig")
    assert "keepalive: true" in source
