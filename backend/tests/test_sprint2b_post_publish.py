"""Sprint 2B: post-publication success card and owner empty-feedback states."""
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
SHARE = (BACKEND_DIR.parent / "static" / "share.js").read_text(encoding="utf-8")
INDEX = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
DETAIL = (FRONTEND_DIR / "project_detail.html").read_text(encoding="utf-8")
RESULTS = (FRONTEND_DIR / "project_results.html").read_text(encoding="utf-8")


def test_success_card_shows_url_copy_more_options_and_guidance():
    assert "Project link" in SHARE
    assert "Share this link with 2" in SHARE
    assert "More share options" in SHARE
    assert "Copy link" in SHARE
    assert "Continue to My Projects" in SHARE
    assert "View project" in SHARE
    assert "makeCopyLinkButton" in SHARE


def test_success_copy_uses_canonical_url_and_tracks():
    # copy button uses copyText(url, 'Link copied') and tracks share_copy_link
    assert "copyText(url, 'Link copied')" in SHARE
    assert "track('share_copy_link', projectId)" in SHARE
    # no duplicate copy-link control in more-options panel
    assert "omitCopyLink: true" in SHARE


def test_more_share_options_toggle_preserves_single_show_event():
    assert "track('share_ui_shown', data.projectId)" in SHARE
    assert "shareUiShown = true" in SHARE
    assert "share-section" in SHARE


def test_owner_empty_state_on_project_detail():
    assert 'id="owner-empty-feedback"' in DETAIL
    assert "No feedback yet" in DETAIL
    assert "Share this project with 2" in DETAIL
    assert 'id="owner-copy-link"' in DETAIL
    assert 'id="owner-share-project"' in DETAIL
    # only rendered in owner branch
    owner_block_start = DETAIL.find("if (data.is_owner) {")
    feedback_form_start = DETAIL.find("html += '<div class=\"eyebrow\">Your feedback</div>';", owner_block_start)
    owner_block = DETAIL[owner_block_start:feedback_form_start]
    assert "owner-empty-feedback" in owner_block
    assert "ownerCount > 0" in owner_block
    assert "copyProjectLink(resolvedProjectId)" in DETAIL


def test_non_owner_has_no_owner_empty_state():
    owner_start = DETAIL.find("if (data.is_owner) {")
    feedback_form_start = DETAIL.find("html += '<div class=\"eyebrow\">Your feedback</div>';", owner_start)
    owner_block = DETAIL[owner_start:feedback_form_start]
    non_owner_block = DETAIL[feedback_form_start:feedback_form_start + 1200]
    assert "owner-empty-feedback" not in non_owner_block
    assert "owner-empty-feedback" in owner_block
    assert "Your feedback" in non_owner_block


def test_results_owner_empty_state_has_copy_share_and_guidance():
    assert 'id="owner-results-copy-link"' in RESULTS
    assert 'id="owner-results-share-project"' in RESULTS
    assert "Share this link with 2" in RESULTS
    assert "copyResultsProjectLink" in RESULTS
    assert "if (data.is_owner && hasQuestion)" in RESULTS
    # preserves existing actions
    assert "primaryActionLabel(data.is_owner, hasQuestion)" in RESULTS
    assert "Discover projects" in RESULTS


def test_existing_non_empty_results_behavior_preserved():
    assert "renderSummaryCard('How clear is it?'" in RESULTS
    assert "Written feedback" in RESULTS
    assert "downloadResultsCsv" in RESULTS


def test_keyboard_accessible_focus_styles_present():
    css = (BACKEND_DIR.parent / "static" / "shared.css").read_text(encoding="utf-8")
    assert ".success-link-url:focus-visible" in css
    assert ".success-copy-link:focus-visible" in css
    assert "overflow-wrap: anywhere" in css
