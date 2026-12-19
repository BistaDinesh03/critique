# Test Coverage Map

A quick guide to which test files in [`backend/tests/`](../backend/tests/) cover each part of Critique, along with copy-pasteable commands for running focused checks.

> **Note:** This map groups tests by product surface rather than listing individual test functions or hardcoded counts. Check `pytest`'s own output for live counts.

---

## Quick Commands

Run all commands from `backend/`:

```bash
# Full suite (same as CI)
GITHUB_CLIENT_ID=ci-test-client-id python -m pytest tests/ -q

# Local default (conftest.py defaults GITHUB_CLIENT_ID)
python -m pytest tests/ -q

# Frontend DOM render tests only (requires Node.js)
python -m pytest tests/ -m frontend_render -q

# Visual regression tests (optional; requires Playwright)
python -m pytest tests/test_visual_regression.py -q

# Discover ranking benchmark (excluded from default CI)
RUN_BENCHMARKS=1 python -m pytest tests/test_discover_benchmark.py -v -s
```

---

## 1. Core API & Backend Modules

| Surface | Test Files | Focused Command (`cd backend`) |
|---|---|---|
| **App shell & health** | [`test_main.py`](../backend/tests/test_main.py), [`test_error_handling.py`](../backend/tests/test_error_handling.py), [`test_error_handling_unit.py`](../backend/tests/test_error_handling_unit.py), [`test_global_error_handler.py`](../backend/tests/test_global_error_handler.py), [`test_not_found.py`](../backend/tests/test_not_found.py) | `python -m pytest tests/test_main.py tests/test_error_handling.py -q` |
| **Auth, OAuth, Email & CSRF** | [`test_login_flow.py`](../backend/tests/test_login_flow.py), [`test_oauth_state.py`](../backend/tests/test_oauth_state.py), [`test_email_auth.py`](../backend/tests/test_email_auth.py), [`test_email_cooldown_bounds.py`](../backend/tests/test_email_cooldown_bounds.py), [`test_email_timeout.py`](../backend/tests/test_email_timeout.py), [`test_auth_endpoint_contracts.py`](../backend/tests/test_auth_endpoint_contracts.py), [`test_session_lifetime.py`](../backend/tests/test_session_lifetime.py), [`test_csrf.py`](../backend/tests/test_csrf.py) | `python -m pytest tests/test_login_flow.py tests/test_email_auth.py tests/test_csrf.py -q` |
| **Projects CRUD & Discover Ranking** | [`test_api.py`](../backend/tests/test_api.py), [`test_ownership.py`](../backend/tests/test_ownership.py), [`test_idor.py`](../backend/tests/test_idor.py), [`test_project_title_update.py`](../backend/tests/test_project_title_update.py), [`test_project_description_update.py`](../backend/tests/test_project_description_update.py), [`test_project_delete_ids.py`](../backend/tests/test_project_delete_ids.py), [`test_project_list_queries.py`](../backend/tests/test_project_list_queries.py), [`test_project_discover_eligibility.py`](../backend/tests/test_project_discover_eligibility.py), [`test_ranking.py`](../backend/tests/test_ranking.py), [`test_discover_ranking_invariants.py`](../backend/tests/test_discover_ranking_invariants.py), [`test_discover_freshness.py`](../backend/tests/test_discover_freshness.py), [`test_hide_answered.py`](../backend/tests/test_hide_answered.py), [`test_latest_active_question.py`](../backend/tests/test_latest_active_question.py) | `python -m pytest tests/test_api.py tests/test_ranking.py tests/test_ownership.py -q` |
| **Feedback Responses** | [`test_responses.py`](../backend/tests/test_responses.py), [`test_ip_hash.py`](../backend/tests/test_ip_hash.py), [`test_ip_hash_compat.py`](../backend/tests/test_ip_hash_compat.py), [`test_feedback_analytics_resilience.py`](../backend/tests/test_feedback_analytics_resilience.py) | `python -m pytest tests/test_responses.py tests/test_ip_hash.py -q` |
| **Results & CSV Export** | [`test_results.py`](../backend/tests/test_results.py), [`test_maker_dashboard_unread.py`](../backend/tests/test_maker_dashboard_unread.py) | `python -m pytest tests/test_results.py tests/test_maker_dashboard_unread.py -q` |
| **Notifications & Weekly Digests** | [`test_maker_notifications.py`](../backend/tests/test_maker_notifications.py), [`test_notification_preferences.py`](../backend/tests/test_notification_preferences.py), [`test_notification_email_rendering.py`](../backend/tests/test_notification_email_rendering.py), [`test_phase2_email_notifications.py`](../backend/tests/test_phase2_email_notifications.py), [`test_digest.py`](../backend/tests/test_digest.py), [`test_digest_builder.py`](../backend/tests/test_digest_builder.py), [`test_internal_digests_run.py`](../backend/tests/test_internal_digests_run.py), [`test_email_rendering.py`](../backend/tests/test_email_rendering.py), [`test_email_design_system.py`](../backend/tests/test_email_design_system.py), [`test_email_schema.py`](../backend/tests/test_email_schema.py) | `python -m pytest tests/test_maker_notifications.py tests/test_digest.py tests/test_internal_digests_run.py -q` |
| **Analytics & Funnel Metrics** | [`test_analytics.py`](../backend/tests/test_analytics.py), [`test_analytics_event_allowlists.py`](../backend/tests/test_analytics_event_allowlists.py), [`test_analytics_trust_boundary.py`](../backend/tests/test_analytics_trust_boundary.py), [`test_analytics_validation.py`](../backend/tests/test_analytics_validation.py), [`test_analytics_dashboard_honesty.py`](../backend/tests/test_analytics_dashboard_honesty.py), [`test_analytics_dashboard_range.py`](../backend/tests/test_analytics_dashboard_range.py), [`test_analytics_owner_config.py`](../backend/tests/test_analytics_owner_config.py), [`test_analytics_page_views.py`](../backend/tests/test_analytics_page_views.py), [`test_analytics_request_id.py`](../backend/tests/test_analytics_request_id.py), [`test_analytics_retry.py`](../backend/tests/test_analytics_retry.py), [`test_analytics_new_events.py`](../backend/tests/test_analytics_new_events.py), [`test_auth_analytics.py`](../backend/tests/test_auth_analytics.py), [`test_share_analytics.py`](../backend/tests/test_share_analytics.py) | `python -m pytest tests/test_analytics.py tests/test_analytics_trust_boundary.py -q` |
| **Badge, SEO & Platform Stats** | [`test_badge.py`](../backend/tests/test_badge.py), [`test_seo.py`](../backend/tests/test_seo.py), [`test_routes_seo.py`](../backend/tests/test_routes_seo.py), [`test_canonical_tags.py`](../backend/tests/test_canonical_tags.py), [`test_social_meta.py`](../backend/tests/test_social_meta.py), [`test_stats.py`](../backend/tests/test_stats.py), [`test_stats_avatars.py`](../backend/tests/test_stats_avatars.py) | `python -m pytest tests/test_badge.py tests/test_routes_seo.py tests/test_stats.py -q` |
| **Database, Migrations & Config** | [`test_database.py`](../backend/tests/test_database.py), [`test_database_pool_config.py`](../backend/tests/test_database_pool_config.py), [`test_migration_safety.py`](../backend/tests/test_migration_safety.py), [`test_sqlite_migration_parity.py`](../backend/tests/test_sqlite_migration_parity.py), [`test_sqlite_fk_and_analytics_validation.py`](../backend/tests/test_sqlite_fk_and_analytics_validation.py), [`test_config_secret_key.py`](../backend/tests/test_secret_key_guard.py), [`test_env_example_sync.py`](../backend/tests/test_env_example_sync.py), [`test_production_deps.py`](../backend/tests/test_production_deps.py) | `python -m pytest tests/test_database.py tests/test_migration_safety.py -q` |
| **Security, Rate Limits & Validation** | [`test_security_headers.py`](../backend/tests/test_security_headers.py), [`test_security_txt.py`](../backend/tests/test_security_txt.py), [`test_rate_limit.py`](../backend/tests/test_rate_limit.py), [`test_api_docs_rate_limits.py`](../backend/tests/test_api_docs_rate_limits.py), [`test_request_id_validation.py`](../backend/tests/test_request_id_validation.py), [`test_schema_whitespace.py`](../backend/tests/test_schema_whitespace.py), [`test_xss.py`](../backend/tests/test_xss.py), [`test_privacy.py`](../backend/tests/test_privacy.py) | `python -m pytest tests/test_security_headers.py tests/test_rate_limit.py tests/test_xss.py -q` |

---

## 2. Frontend Pages

Most frontend behavior is tested with the Node-based DOM harness; see [Frontend Render Harness](frontend-render-harness.md) for how it works and [Visual Regression](visual-regression.md) for screenshot baselines.

| Page | Test Files | Visual Baselines |
|---|---|---|
| **Homepage** ([`index.html`](../frontend/index.html)) | [`test_homepage_community.py`](../backend/tests/test_homepage_community.py), [`test_homepage_testimonial_carousel.py`](../backend/tests/test_homepage_testimonial_carousel.py), [`test_project_form.py`](../backend/tests/test_project_form.py), [`test_project_form_unsaved_warning.py`](../backend/tests/test_project_form_unsaved_warning.py), [`test_step3_contextual_prompt.py`](../backend/tests/test_step3_contextual_prompt.py), [`test_sprint2a_activation_analytics.py`](../backend/tests/test_sprint2a_activation_analytics.py), [`test_sprint2b_post_publish.py`](../backend/tests/test_sprint2b_post_publish.py), [`test_sprint2c_activation_analytics.py`](../backend/tests/test_sprint2c_activation_analytics.py), [`test_phase3_growth_conversion.py`](../backend/tests/test_phase3_growth_conversion.py) | [`homepage_*.png`](../backend/tests/visual_baselines/) + auth modal states |
| **Discover** ([`discover.html`](../frontend/discover.html)) | [`test_discover_search.py`](../backend/tests/test_discover_search.py), [`test_discover_empty_state.py`](../backend/tests/test_discover_empty_state.py), [`test_discover_card_heading.py`](../backend/tests/test_discover_card_heading.py), [`test_discover_scroll_preservation.py`](../backend/tests/test_discover_scroll_preservation.py), [`test_discover_share.py`](../backend/tests/test_discover_share.py), [`test_hide_answered_ui.py`](../backend/tests/test_hide_answered_ui.py), [`test_has_responded_badge_ui.py`](../backend/tests/test_has_responded_badge_ui.py), [`test_card_alt_text.py`](../backend/tests/test_card_alt_text.py) | — |
| **Project Detail** ([`project_detail.html`](../frontend/project_detail.html)) | [`test_feedback_flow.py`](../backend/tests/test_feedback_flow.py), [`test_feedback_draft_autosave.py`](../backend/tests/test_feedback_draft_autosave.py), [`test_feedback_ux_sprint1.py`](../backend/tests/test_feedback_ux_sprint1.py), [`test_disable_response_form.py`](../backend/tests/test_disable_response_form.py), [`test_project_detail_has_responded.py`](../backend/tests/test_project_detail_has_responded.py), [`test_project_detail_share.py`](../backend/tests/test_project_detail_share.py), [`test_project_pages.py`](../backend/tests/test_project_pages.py), [`test_project_preview.py`](../backend/tests/test_project_preview.py) | — |
| **Project Results** ([`project_results.html`](../frontend/project_results.html)) | [`test_results_ui.py`](../backend/tests/test_results_ui.py), [`test_print_styles.py`](../backend/tests/test_print_styles.py) | — |
| **My Projects** ([`my_projects.html`](../frontend/my_projects.html)) | [`test_my_projects_states.py`](../backend/tests/test_my_projects_states.py), [`test_my_projects_title_edit.py`](../backend/tests/test_my_projects_title_edit.py), [`test_my_projects_last_feedback.py`](../backend/tests/test_my_projects_last_feedback.py), [`test_my_projects_last_feedback_render.py`](../backend/tests/test_my_projects_last_feedback_render.py), [`test_delete_dialog_ui.py`](../backend/tests/test_delete_dialog_ui.py) | — |
| **Email Preferences** ([`email_preferences.html`](../frontend/email_preferences.html)) | [`test_email_preferences_ui.py`](../backend/tests/test_email_preferences_ui.py) | — |
| **404 Page** ([`404.html`](../frontend/404.html)) | [`test_not_found_ui.py`](../backend/tests/test_not_found_ui.py) | — |

Focused command for all major page-state tests:

```bash
cd backend
python -m pytest tests/test_my_projects_states.py tests/test_feedback_flow.py tests/test_results_ui.py tests/test_discover_search.py -q
```

---

## 3. Shared Frontend Helpers, Auth UI & Accessibility

| Surface | Test Files |
|---|---|
| **Auth & Session UI** | [`test_auth_state_ui.py`](../backend/tests/test_auth_state_ui.py), [`test_auth_choice_ui.py`](../backend/tests/test_auth_choice_ui.py), [`test_auth_cancelled_banner.py`](../backend/tests/test_auth_cancelled_banner.py), [`test_early_auth_state.py`](../backend/tests/test_early_auth_state.py), [`test_email_link_error_banner.py`](../backend/tests/test_email_link_error_banner.py) |
| **Sharing & Clipboard** ([`share.js`](../static/share.js)) | [`test_project_share.py`](../backend/tests/test_project_share.py), [`test_sprint2b_clipboard.py`](../backend/tests/test_sprint2b_clipboard.py) |
| **Shared UI, Theme & Nav** ([`ui.js`](../static/ui.js)) | [`test_dark_mode.py`](../backend/tests/test_dark_mode.py), [`test_theme_toggle.py`](../backend/tests/test_theme_toggle.py), [`test_navigation_current_page.py`](../backend/tests/test_navigation_current_page.py), [`test_back_to_top.py`](../backend/tests/test_back_to_top.py), [`test_footer_year.py`](../backend/tests/test_footer_year.py), [`test_loading_ux.py`](../backend/tests/test_loading_ux.py), [`test_resume_motion.py`](../backend/tests/test_resume_motion.py), [`test_screenshot_fallback.py`](../backend/tests/test_screenshot_fallback.py), [`test_favicons.py`](../backend/tests/test_favicons.py) |
| **Accessibility & Modals** | [`test_aria_live_regions.py`](../backend/tests/test_aria_live_regions.py), [`test_toast_announcements.py`](../backend/tests/test_toast_announcements.py), [`test_confirm_modal_focus.py`](../backend/tests/test_confirm_modal_focus.py), [`test_confirm_description.py`](../backend/tests/test_confirm_description.py) |
| **Frontend XSS & Harness** | [`test_frontend_xss.py`](../backend/tests/test_frontend_xss.py), [`test_frontend_render_markers.py`](../backend/tests/test_frontend_render_markers.py) |

---

## 4. Scripts & Documentation Checks

| Surface | Test Files |
|---|---|
| **Maintainer & Dev Scripts** | [`test_review_pr.py`](../backend/tests/test_review_pr.py), [`test_contributor.py`](../backend/tests/test_contributor.py), [`test_contributor_opportunities.py`](../backend/tests/test_contributor_opportunities.py), [`test_quickstart.py`](../backend/tests/test_quickstart.py) |
| **Docs & Localization** | [`test_markdown_links.py`](../backend/tests/test_markdown_links.py), [`test_localized_readme.py`](../backend/tests/test_localized_readme.py) |

---

## Known Coverage Gaps

- **PostgreSQL-specific runtime & migrations**: The test suite runs against SQLite (`backend/critique_test.db`), so PostgreSQL-only behavior is not exercised in CI.
- **Test database isolation**: All pytest tests share `backend/critique_test.db` ([Issue #250](https://github.com/BistaDinesh03/critique/issues/250)).
- **Other tracked test gaps**: See [Issue #200](https://github.com/BistaDinesh03/critique/issues/200), [Issue #202](https://github.com/BistaDinesh03/critique/issues/202), and [Issue #224](https://github.com/BistaDinesh03/critique/issues/224) for additional open testing improvements.
