"""Visual regression tests for Critique's homepage and auth screens.

These tests render real pages in Chromium and compare screenshots against
committed baselines. They are skipped when Playwright or Chromium is unavailable.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import shutil

try:
    from playwright.sync_api import expect, sync_playwright
    _pw_ok = True
except Exception:
    _pw_ok = False
    sync_playwright = None
    expect = None

pytestmark = [
    pytest.mark.skipif(not _pw_ok, reason="playwright not installed"),
]

BASE_URL = os.environ.get("CRITIQUE_BASE_URL", "http://127.0.0.1:8099")
BASELINE_DIR = Path(__file__).resolve().parent / "visual_baselines"
VIEWPORTS = [375, 496, 511, 768, 1024, 1280, 1440]
RESPONSIVE_WIDTHS = [320, 360, 375, 390, 430, 768, 1024, 1280, 1440]
PREFERENCES_FIXTURE = {
    "feedback_emails_enabled": True,
    "digest_enabled": True,
    "has_usable_email": True,
    "has_email": True,
    "email_verified": True,
}
PROJECTS_FIXTURE = [
    {
        "id": 1,
        "title": "Weather App",
        "description": "A tiny forecast app",
        "response_count": 2,
        "unread_count": 1,
        "image_url": None,
    },
    {
        "id": 2,
        "title": "Notes CLI",
        "description": "A tiny notes app",
        "response_count": 0,
        "unread_count": 0,
        "image_url": None,
    },
]


def _fulfill_json(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _mock_signed_in_maker(page, preferences=None, projects=None):
    """Keep browser checks local: no session, database or email requests."""
    page.route(
        re.compile(r".*/auth/check(?:\?.*)?$"),
        lambda route: _fulfill_json(route, {"authenticated": True}),
    )
    page.route(
        re.compile(r".*/api/notifications/preferences(?:\?.*)?$"),
        lambda route: _fulfill_json(
            route, PREFERENCES_FIXTURE if preferences is None else preferences
        ),
    )
    page.route(
        re.compile(r".*/api/projects/my/list(?:\?.*)?$"),
        lambda route: _fulfill_json(
            route, PROJECTS_FIXTURE if projects is None else projects
        ),
    )


def _server_ready():
    import urllib.request
    try:
        urllib.request.urlopen(BASE_URL + "/health", timeout=2)
        return True
    except Exception:
        return False


def _browser_available():
    if not _pw_ok:
        return False
    try:
        p = sync_playwright().start()
        b = p.chromium.launch()
        b.close()
        p.stop()
        return True
    except Exception:
        return False


def _start_server():
    """Start uvicorn if not already running; return process or None."""
    if _server_ready():
        return None
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8099"],
        cwd=str(Path(__file__).resolve().parent.parent),
        env={**os.environ, "GITHUB_CLIENT_ID": os.environ.get("GITHUB_CLIENT_ID", "ci-test-client-id")},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(30):
        if _server_ready():
            return proc
        time.sleep(0.5)
    proc.terminate()
    return None


def _compare_images(actual_path, baseline_path, tolerance=0.15):
    from PIL import Image
    if not baseline_path.exists():
        return "missing_baseline"
    a = Image.open(actual_path).convert("RGB")
    b = Image.open(baseline_path).convert("RGB")
    if a.size != b.size:
        return f"size_mismatch {a.size} vs {b.size}"
    import math
    diff = 0
    total = a.size[0] * a.size[1]
    pa = list(a.getdata())
    pb = list(b.getdata())
    for ca, cb in zip(pa, pb):
        if ca != cb:
            diff += 1
    ratio = diff / total
    if ratio > tolerance:
        return f"diff_ratio {ratio:.4f} > {tolerance}"
    return None


def test_homepage_no_horizontal_overflow():
    if not _browser_available():
        pytest.skip("chromium not available")
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for w in VIEWPORTS:
                ctx = browser.new_context(viewport={"width": w, "height": 900})
                page = ctx.new_page()
                page.goto(BASE_URL + "/")
                page.wait_for_load_state("networkidle")
                overflow = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
                assert not overflow, f"horizontal overflow at {w}px"
                ctx.close()
            browser.close()
    finally:
        if proc:
            proc.terminate()


def test_homepage_screenshot_regression():
    if not _browser_available():
        pytest.skip("chromium not available")
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for w in VIEWPORTS:
                ctx = browser.new_context(viewport={"width": w, "height": 900})
                page = ctx.new_page()
                page.goto(BASE_URL + "/")
                page.wait_for_load_state("networkidle")
                path = BASELINE_DIR / f"homepage_{w}.png"
                actual = BASELINE_DIR / f"homepage_{w}_actual.png"
                page.screenshot(path=str(actual), full_page=False)
                result = _compare_images(actual, path)
                if result == "missing_baseline":
                    if os.environ.get("GENERATE_VISUAL_BASELINES") == "1":
                        actual.rename(path)
                        print(f"Created baseline: {path}")
                    else:
                        raise AssertionError(
                            f"homepage {w}px: missing baseline screenshot {path.name}. "
                            "Run with GENERATE_VISUAL_BASELINES=1 to create it intentionally."
                        )
                elif result:
                    raise AssertionError(f"homepage {w}px: {result}")
                else:
                    actual.unlink(missing_ok=True)
                ctx.close()
            browser.close()
    finally:
        if proc:
            proc.terminate()


def test_myprojects_no_horizontal_overflow():
    if not _browser_available():
        pytest.skip("chromium not available")
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for w in VIEWPORTS:
                ctx = browser.new_context(viewport={"width": w, "height": 900})
                page = ctx.new_page()
                page.goto(BASE_URL + "/my-projects")
                page.wait_for_load_state("networkidle")
                overflow = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
                assert not overflow, f"horizontal overflow at {w}px on my-projects"
                ctx.close()
            browser.close()
    finally:
        if proc:
            proc.terminate()


TAP_TARGET_VIEWPORTS = [320, 360, 375, 390, 430, 480, 1280]


def test_header_controls_meet_tap_targets_and_stay_compact_at_mobile_widths():
    if not _browser_available():
        pytest.skip("chromium not available")
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for w in TAP_TARGET_VIEWPORTS:
                ctx = browser.new_context(viewport={"width": w, "height": 900})
                page = ctx.new_page()
                page.goto(BASE_URL + "/", wait_until="networkidle")

                overflow = page.evaluate(
                    "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                )
                assert not overflow, f"horizontal overflow at {w}px"

                header_box = page.locator(".navbar").bounding_box()
                assert header_box is not None
                assert header_box["x"] >= 0
                assert header_box["x"] + header_box["width"] <= w + 0.01

                navbar_toggle = page.locator("#navbar-toggle")
                theme_toggle = page.locator("#theme-toggle")
                if w <= 768:
                    assert navbar_toggle.is_visible(), f"navbar-toggle hidden at {w}px"
                    toggle_box = navbar_toggle.bounding_box()
                    assert toggle_box["width"] >= 44
                    assert toggle_box["height"] >= 44
                    brand_box = page.locator(".navbar-brand").bounding_box()
                    assert brand_box["x"] + brand_box["width"] <= toggle_box["x"]
                    icon_box = navbar_toggle.locator("svg").bounding_box()
                    assert icon_box["width"] == pytest.approx(22, abs=0.1)
                    assert icon_box["height"] == pytest.approx(22, abs=0.1)

                    navbar_toggle.click()
                    assert page.locator("#navbar-nav").is_visible()
                    assert theme_toggle.is_visible()
                    overflow_open = page.evaluate(
                        "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                    )
                    assert not overflow_open, f"horizontal overflow with nav open at {w}px"
                    nav_box = page.locator("#navbar-nav").bounding_box()
                    assert nav_box is not None
                    assert nav_box["x"] >= 0
                    assert nav_box["x"] + nav_box["width"] <= w + 0.01
                else:
                    assert not navbar_toggle.is_visible()
                    assert theme_toggle.is_visible()

                theme_box = theme_toggle.bounding_box()
                assert theme_box["width"] >= 44
                assert theme_box["height"] >= 44
                theme_icon_box = page.locator("#theme-toggle svg:visible").bounding_box()
                assert theme_icon_box["width"] == pytest.approx(16, abs=0.1)
                assert theme_icon_box["height"] == pytest.approx(16, abs=0.1)
                ctx.close()
            browser.close()
    finally:
        if proc:
            proc.terminate()


def test_email_preferences_responsive_layout_and_controls(auth_visual_browser):
    """The settings page stays usable and overflow-free at every target width."""
    for w in RESPONSIVE_WIDTHS:
        ctx = auth_visual_browser.new_context(
            viewport={"width": w, "height": 900}, reduced_motion="reduce"
        )
        page = ctx.new_page()
        _mock_signed_in_maker(page)
        try:
            page.goto(BASE_URL + "/email-preferences", wait_until="networkidle")
            expect(page.get_by_role("heading", name="Email preferences")).to_be_visible()
            expect(page.get_by_role("heading", name="Feedback notifications")).to_be_visible()
            expect(
                page.get_by_role("heading", name="Notification email address")
            ).to_be_visible()
            expect(page.get_by_role("button", name="Save preferences")).to_be_enabled()
            expect(page.get_by_role("link", name="Back to My Projects")).to_be_visible()
            expect(page.get_by_text("No unsaved changes.")).to_be_visible()
            expect(page.get_by_text("Verified", exact=True)).to_be_visible()

            overflow = page.evaluate(
                "document.documentElement.scrollWidth > document.documentElement.clientWidth"
            )
            assert not overflow, f"horizontal overflow at {w}px on email-preferences"

            card_box = page.locator("#preferences-card").bounding_box()
            assert card_box is not None
            assert card_box["x"] >= 0
            assert card_box["x"] + card_box["width"] <= w + 0.01
            if w >= 1024:
                assert card_box["width"] <= 860.01, (
                    f"settings card should stay narrower than desktop width at {w}px"
                )

            for control in (
                page.get_by_role("button", name="Save preferences"),
                page.get_by_role("link", name="Back to My Projects"),
                page.get_by_role("button", name="Send verification link"),
            ):
                box = control.bounding_box()
                assert box is not None
                assert box["height"] >= 44 - 0.01, (
                    f"{control} tap target too short at {w}px: {box}"
                )
                assert box["x"] >= 0
                assert box["x"] + box["width"] <= w + 0.01

            theme_toggle = page.locator("#theme-toggle")
            navbar_toggle = page.locator("#navbar-toggle")
            if w <= 768:
                assert navbar_toggle.is_visible()
                navbar_toggle.click()
                expect(page.locator("#navbar-nav")).to_be_visible()
                assert theme_toggle.is_visible()
                overflow_open = page.evaluate(
                    "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                )
                assert not overflow_open, f"horizontal overflow with nav open at {w}px"
                navbar_toggle.click()
                expect(page.locator("#navbar-nav")).to_be_hidden()
            else:
                assert not navbar_toggle.is_visible()
                assert theme_toggle.is_visible()
        finally:
            ctx.close()


def test_my_projects_notification_status_responsive_and_compact(auth_visual_browser):
    """The compact status bar fits all widths and never competes with Submit."""
    for w in RESPONSIVE_WIDTHS:
        ctx = auth_visual_browser.new_context(
            viewport={"width": w, "height": 900}, reduced_motion="reduce"
        )
        page = ctx.new_page()
        _mock_signed_in_maker(page)
        try:
            page.goto(BASE_URL + "/my-projects", wait_until="networkidle")
            status = page.locator("#notification-disclosure")
            expect(status).to_be_visible()
            expect(status).to_have_attribute("data-state", "on")
            expect(page.locator("#notification-status-title")).to_have_text(
                "Feedback emails are on"
            )
            expect(page.locator("#notification-status-detail")).to_contain_text(
                "Feedback text is never included."
            )
            link = page.get_by_role("link", name="Manage preferences")
            expect(link).to_be_visible()
            assert link.get_attribute("href") == "/email-preferences"
            link_box = link.bounding_box()
            assert link_box is not None
            if w <= 600:
                assert link_box["height"] >= 44 - 0.01, (
                    f"Manage preferences tap target too short at {w}px: {link_box}"
                )

            overflow = page.evaluate(
                "document.documentElement.scrollWidth > document.documentElement.clientWidth"
            )
            assert not overflow, f"horizontal overflow at {w}px on my-projects"

            status_box = status.bounding_box()
            assert status_box is not None
            assert status_box["x"] >= 0
            assert status_box["x"] + status_box["width"] <= w + 0.01
            assert status_box["height"] <= 220, (
                f"notification status too tall at {w}px: {status_box}"
            )
            if w >= 1024:
                assert status_box["height"] <= 80, (
                    f"notification status should stay compact at {w}px: {status_box}"
                )

            header = page.locator(".page-header")
            submit = page.get_by_role("link", name="Submit Project")
            header_box = header.bounding_box()
            submit_box = submit.bounding_box()
            assert header_box is not None and submit_box is not None
            assert status_box["y"] >= header_box["y"] + header_box["height"] - 0.01
            assert submit_box["y"] + submit_box["height"] <= status_box["y"] + 0.01
            overflow_submit = page.evaluate(
                "document.documentElement.scrollWidth > document.documentElement.clientWidth"
            )
            assert not overflow_submit
        finally:
            ctx.close()


def test_card_menu_toggle_meets_44px_target_at_mobile_widths():
    if not _browser_available():
        pytest.skip("chromium not available")
    projects = [
        {
            "id": 1,
            "title": "Weather App",
            "description": "A tiny forecast app",
            "response_count": 0,
            "unread_count": 0,
            "image_url": None,
        },
        {
            "id": 2,
            "title": "Notes CLI",
            "description": "A tiny notes app",
            "response_count": 1,
            "unread_count": 1,
            "image_url": None,
        },
    ]
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for w in TAP_TARGET_VIEWPORTS:
                ctx = browser.new_context(viewport={"width": w, "height": 900})
                page = ctx.new_page()
                page.route(
                    "**/auth/check",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body='{"authenticated":true}',
                    ),
                )
                page.route(
                    "**/api/projects/my/list",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(projects),
                    ),
                )
                page.goto(BASE_URL + "/my-projects", wait_until="networkidle")
                menu_toggles = page.locator(".card-menu-toggle")
                menu_toggles.first.wait_for(state="visible")
                assert menu_toggles.count() == len(projects)

                overflow = page.evaluate(
                    "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                )
                assert not overflow, f"horizontal overflow at {w}px on my-projects"

                for index in range(len(projects)):
                    menu_toggle = menu_toggles.nth(index)
                    box = menu_toggle.bounding_box()
                    assert box["width"] >= 44
                    assert box["height"] >= 44
                    icon_box = menu_toggle.locator("svg").bounding_box()
                    assert icon_box["width"] == pytest.approx(18, abs=0.1)
                    assert icon_box["height"] == pytest.approx(18, abs=0.1)

                    menu_toggle.click()
                    menu = page.locator(".card-menu-list").nth(index)
                    assert menu.is_visible()
                    assert menu_toggle.get_attribute("aria-expanded") == "true"
                    menu_box = menu.bounding_box()
                    assert menu_box["x"] >= 0, (
                        f"card {index} menu clipped on the left at {w}px"
                    )
                    assert menu_box["x"] + menu_box["width"] <= w + 0.01, (
                        f"card {index} menu clipped on the right at {w}px"
                    )
                    overflow_open = page.evaluate(
                        "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                    )
                    assert not overflow_open, (
                        f"horizontal overflow with card {index} menu open at {w}px"
                    )
                ctx.close()
            browser.close()
    finally:
        if proc:
            proc.terminate()


def test_login_prompt_visible():
    if not _browser_available():
        pytest.skip("chromium not available")
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 496, "height": 900})
            page = ctx.new_page()
            page.goto(BASE_URL + "/my-projects")
            page.wait_for_load_state("networkidle")
            # login prompt should be visible
            prompt = page.query_selector(".login-prompt")
            assert prompt is not None, "login prompt not rendered"
            # email button visible
            btn = page.query_selector(".login-prompt-actions .btn-secondary")
            assert btn is not None, "email button not rendered"
            box = btn.bounding_box()
            assert box and box["width"] > 0 and box["height"] > 0
            ctx.close()
            browser.close()
    finally:
        if proc:
            proc.terminate()


@pytest.fixture(scope="module")
def auth_visual_browser():
    """Reuse one local server and Chromium process for the auth-state matrix."""
    if not _browser_available():
        pytest.skip("chromium not available")
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            yield browser
            browser.close()
    finally:
        if proc:
            proc.terminate()


def _auth_page(browser, width):
    context = browser.new_context(
        viewport={"width": width, "height": 900},
        reduced_motion="reduce",
    )
    page = context.new_page()
    page.route(
        "**/auth/check",
        lambda route: route.fulfill(
            status=401,
            content_type="application/json",
            body='{"detail":"Not authenticated"}',
        ),
    )
    page.route(
        "**/api/projects/my/list",
        lambda route: route.fulfill(
            status=401,
            content_type="application/json",
            body='{"detail":"Not authenticated"}',
        ),
    )
    # A test click on the GitHub option must never start the real OAuth flow.
    page.route("**/auth/login*", lambda route: route.abort())
    page.goto(BASE_URL + "/my-projects", wait_until="networkidle")
    page.locator(".login-prompt").wait_for()
    return context, page


def _auth_snapshot(page, state, width):
    overflow = page.evaluate(
        "document.documentElement.scrollWidth > document.documentElement.clientWidth"
    )
    assert not overflow, f"horizontal overflow in {state} at {width}px"

    path = BASELINE_DIR / f"auth_{state}_{width}.png"
    actual = BASELINE_DIR / f"auth_{state}_{width}_actual.png"
    page.screenshot(path=str(actual), full_page=False, animations="disabled")
    result = _compare_images(actual, path)
    if result == "missing_baseline":
        if os.environ.get("GENERATE_VISUAL_BASELINES") == "1":
            actual.replace(path)
            print(f"Created baseline: {path}")
        else:
            raise AssertionError(
                f"{state} {width}px: missing baseline screenshot {path.name}. "
                "Run with GENERATE_VISUAL_BASELINES=1 to create it intentionally."
            )
    elif result:
        raise AssertionError(f"{state} {width}px: {result}")
    else:
        actual.unlink(missing_ok=True)


def test_auth_snapshot_keeps_failed_image_for_ci_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "BASELINE_DIR", tmp_path)
    monkeypatch.setattr(
        sys.modules[__name__],
        "_compare_images",
        lambda *_: "diff_ratio 1.0 > 0.15",
    )

    class FakePage:
        def evaluate(self, _script):
            return False

        def screenshot(self, *, path, **_kwargs):
            Path(path).write_bytes(b"actual screenshot")

    with pytest.raises(AssertionError, match="diff_ratio 1.0"):
        _auth_snapshot(FakePage(), "email_recovered", 496)

    assert (tmp_path / "auth_email_recovered_496_actual.png").exists()


@pytest.mark.parametrize("width", VIEWPORTS)
def test_logged_out_auth_choice_visual(auth_visual_browser, width):
    context, page = _auth_page(auth_visual_browser, width)
    try:
        assert page.get_by_role("heading", name="Sign in required").is_visible()
        assert page.get_by_role("link", name="Continue with GitHub").is_visible()
        assert page.get_by_role("button", name="Continue with email").is_visible()
        _auth_snapshot(page, "logged_out", width)
    finally:
        context.close()


@pytest.mark.parametrize("width", VIEWPORTS)
def test_github_login_pending_visual_does_not_start_oauth(auth_visual_browser, width):
    context, page = _auth_page(auth_visual_browser, width)
    oauth_requests = []
    page.on(
        "request",
        lambda request: oauth_requests.append(request.url)
        if "/auth/login" in request.url
        else None,
    )
    try:
        login = page.get_by_role("link", name="Continue with GitHub")
        # Prevent navigation after the real click handler updates the pending UI.
        login.evaluate("el => el.addEventListener('click', event => event.preventDefault(), {once: true})")
        login.click()
        pending = page.locator(".login-prompt-actions a")
        assert pending.get_attribute("aria-busy") == "true"
        assert "Connecting to GitHub" in pending.inner_text()
        assert page.url.endswith("/my-projects")
        assert oauth_requests == [], f"unexpected OAuth request: {oauth_requests}"
        _auth_snapshot(page, "github_pending", width)
    finally:
        context.close()


@pytest.mark.parametrize("width", VIEWPORTS)
def test_email_link_pending_visual_disables_auth_controls(auth_visual_browser, width):
    context, page = _auth_page(auth_visual_browser, width)
    try:
        page.get_by_role("button", name="Continue with email").click()
        page.get_by_label("Email").fill("builder@example.com")
        page.evaluate(
            """() => {
                const nativeFetch = window.fetch.bind(window);
                window.__emailRequestStarted = false;
                window.fetch = (input, init) => {
                    if (String(input) === '/auth/email/start') {
                        window.__emailRequestStarted = true;
                        return new Promise(resolve => { window.__finishEmailRequest = resolve; });
                    }
                    return nativeFetch(input, init);
                };
            }"""
        )
        page.get_by_role("button", name="Email me a sign-in link").click()
        page.wait_for_function("window.__emailRequestStarted === true")
        send = page.get_by_role("button", name="Sending sign-in link")
        back = page.get_by_role("button", name="Back to sign-in options")
        assert send.is_disabled()
        assert send.get_attribute("aria-busy") == "true"
        assert back.is_disabled()
        _auth_snapshot(page, "email_pending", width)
    finally:
        context.close()


@pytest.mark.parametrize("width", VIEWPORTS)
def test_email_validation_error_visual(auth_visual_browser, width):
    context, page = _auth_page(auth_visual_browser, width)
    email_requests = []
    page.on(
        "request",
        lambda request: email_requests.append(request.url)
        if "/auth/email/start" in request.url
        else None,
    )
    try:
        page.get_by_role("button", name="Continue with email").click()
        page.get_by_label("Email").fill("not-an-email")
        page.get_by_role("button", name="Email me a sign-in link").click()
        error = page.get_by_role("alert")
        assert error.is_visible()
        assert "Enter a valid email address" in error.inner_text()
        assert page.get_by_label("Email").get_attribute("aria-invalid") == "true"
        assert email_requests == [], "invalid email must not reach the endpoint"
        _auth_snapshot(page, "email_validation_error", width)
    finally:
        context.close()


@pytest.mark.parametrize("width", VIEWPORTS)
def test_email_request_failure_visual_is_retryable(auth_visual_browser, width):
    context, page = _auth_page(auth_visual_browser, width)
    page.route(
        "**/auth/email/start",
        lambda route: route.fulfill(
            status=503,
            content_type="application/json",
            body='{"detail":"mocked delivery failure"}',
        ),
    )
    try:
        page.get_by_role("button", name="Continue with email").click()
        page.get_by_label("Email").fill("builder@example.com")
        page.get_by_role("button", name="Email me a sign-in link").click()
        error = page.get_by_role("alert")
        expect(error).to_be_visible()
        expect(error).to_have_text(
            "We couldn't send the link. Check your connection and try again."
        )
        expect(page.get_by_role("button", name="Email me a sign-in link")).to_be_enabled()
        _auth_snapshot(page, "email_request_failure", width)
    finally:
        context.close()


@pytest.mark.parametrize("width", VIEWPORTS)
def test_email_auth_error_recovers_after_a_retry(auth_visual_browser, width):
    context, page = _auth_page(auth_visual_browser, width)
    response_count = 0

    def email_response(route):
        nonlocal response_count
        response_count += 1
        if response_count == 1:
            route.fulfill(
                status=503,
                content_type="application/json",
                body='{"detail":"mocked delivery failure"}',
            )
        else:
            route.fulfill(
                status=200,
                content_type="application/json",
                body='{"ok":true,"sent":false}',
            )

    page.route("**/auth/email/start", email_response)
    try:
        page.get_by_role("button", name="Continue with email").click()
        email = page.get_by_label("Email")
        email.fill("builder@example.com")
        page.get_by_role("button", name="Email me a sign-in link").click()
        expect(page.get_by_role("alert")).to_be_visible()
        _auth_snapshot(page, "email_error_recovery", width)

        page.get_by_role("button", name="Email me a sign-in link").click()
        expect(page.get_by_role("heading", name="Request received")).to_be_visible()
        expect(page.get_by_text("We sent a secure sign-in link")).to_have_count(0)
        assert response_count == 2
        _auth_snapshot(page, "email_recovered", width)
    finally:
        context.close()


@pytest.mark.parametrize("width", VIEWPORTS)
def test_existing_session_is_restored_after_reload(auth_visual_browser, width):
    context = auth_visual_browser.new_context(
        viewport={"width": width, "height": 900},
        reduced_motion="reduce",
    )
    context.add_cookies(
        [{"name": "critique_session", "value": "mock-session", "url": BASE_URL}]
    )
    page = context.new_page()
    seen_session_cookies = []

    def authenticated(route):
        seen_session_cookies.append(route.request.headers.get("cookie", ""))
        route.fulfill(
            status=200,
            content_type="application/json",
            body='{"authenticated":true}',
        )

    page.route("**/auth/check", authenticated)
    page.route(
        "**/api/projects/my/list",
        lambda route: route.fulfill(status=200, content_type="application/json", body="[]"),
    )
    page.route(
        "**/api/notifications/preferences",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(PREFERENCES_FIXTURE),
        ),
    )
    try:
        page.goto(BASE_URL + "/my-projects", wait_until="networkidle")
        page.wait_for_function(
            "getComputedStyle(document.getElementById('logout-btn')).display !== 'none'"
        )
        assert page.locator("#login-btn").get_attribute("style") == "display: none;"
        assert page.locator("#logout-btn").get_attribute("style") == "display: inline;"
        assert page.get_by_role("heading", name="No projects yet").is_visible()
        page.reload(wait_until="networkidle")
        page.wait_for_function(
            "getComputedStyle(document.getElementById('logout-btn')).display !== 'none'"
        )
        assert page.locator("#login-btn").get_attribute("style") == "display: none;"
        assert page.locator("#logout-btn").get_attribute("style") == "display: inline;"
        assert len(seen_session_cookies) >= 2
        assert all("critique_session=mock-session" in value for value in seen_session_cookies)
        _auth_snapshot(page, "session_restored", width)
    finally:
        context.close()


PROJECT_DETAIL_FIXTURE = {
    "id": 1,
    "title": "Weather App",
    "description": "A tiny forecast app with hourly charts.",
    "url": "https://example.com/weather",
    "image_url": None,
    "feedback_count": 2,
    "created_at": "2026-01-01T00:00:00Z",
    "questions": [
        {"id": 1, "prompt": "Is the forecast layout clear?", "question_type": "rating"},
        {"id": 2, "prompt": "What would you improve?", "question_type": "text"},
    ],
}

PROJECT_RESULTS_FIXTURE = {
    "project": PROJECT_DETAIL_FIXTURE,
    "responses": [
        {
            "id": 10,
            "created_at": "2026-01-02T00:00:00Z",
            "answers": [
                {"question_id": 1, "rating": 5, "text": None},
                {"question_id": 2, "rating": None, "text": "Great contrast and typography."},
            ],
        }
    ],
}


def _assert_page_visual_baselines(page_name, url_path, setup_routes):
    if not _browser_available():
        pytest.skip("chromium not available")
    proc = _start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for w in VIEWPORTS:
                ctx = browser.new_context(viewport={"width": w, "height": 900})
                page = ctx.new_page()
                setup_routes(page)
                page.goto(BASE_URL + url_path, wait_until="networkidle")
                path = BASELINE_DIR / f"{page_name}_{w}.png"
                actual = BASELINE_DIR / f"{page_name}_{w}_actual.png"
                page.screenshot(path=str(actual), full_page=False)
                result = _compare_images(actual, path)
                if result == "missing_baseline":
                    if os.environ.get("GENERATE_VISUAL_BASELINES") == "1":
                        actual.rename(path)
                    else:
                        raise AssertionError(
                            f"{page_name} {w}px: missing baseline screenshot {path.name}. "
                            "Run with GENERATE_VISUAL_BASELINES=1 to create it intentionally."
                        )
                elif result:
                    raise AssertionError(f"{page_name} {w}px: {result}")
                else:
                    actual.unlink(missing_ok=True)
                ctx.close()
            browser.close()
    finally:
        if proc:
            proc.terminate()


def test_project_detail_screenshot_regression():
    def setup(page):
        page.route(
            re.compile(r".*/auth/check(?:\?.*)?$"),
            lambda route: _fulfill_json(route, {"authenticated": False}),
        )
        page.route(
            re.compile(r".*/api/projects/1(?:\?.*)?$"),
            lambda route: _fulfill_json(route, PROJECT_DETAIL_FIXTURE),
        )

    _assert_page_visual_baselines("project_detail", "/project.html?id=1", setup)


def test_project_results_screenshot_regression():
    def setup(page):
        _mock_signed_in_maker(page)
        page.route(
            re.compile(r".*/api/projects/1/results(?:\?.*)?$"),
            lambda route: _fulfill_json(route, PROJECT_RESULTS_FIXTURE),
        )

    _assert_page_visual_baselines("project_results", "/results.html?id=1", setup)
