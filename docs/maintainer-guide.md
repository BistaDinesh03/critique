# Maintainer Pull Request Review Checklist

Use this checklist when reviewing pull requests for Critique. Apply the checks relevant to the changes in the PR, and record any issues that need to be addressed before merging. This checklist supports review; it does not guarantee approval or a merge.
## 1. Tests

- [ ] Check that appropriate tests cover the changed behaviour.
- [ ] Check that relevant existing tests still pass.
- [ ] Verify that new behaviour and important edge cases are tested.
- [ ] Record which checks were run and any failures or limitations.

## 2. Analytics

- [ ] If a new analytics event is introduced, verify that it is added to both analytics allowlists.
- [ ] Check that event names are consistent between event tracking and the analytics dashboard.
- [ ] Verify that relevant analytics validation and dashboard behaviour are tested.

## 3. Security and Caching

- [ ] Check that security-related HTTP headers are asserted in tests where applicable.
- [ ] Check that cache-control headers and caching behaviour are tested where applicable.
- [ ] Verify that changes do not unintentionally weaken existing security or caching protections.

## 4. Database Migrations

- [ ] Check that schema changes use additive, backward-compatible migrations where appropriate.
- [ ] Verify that migrations work with both SQLite and PostgreSQL.
- [ ] Consider existing data and installations when reviewing schema changes.
- [ ] Check that migration and rollback behaviour is tested where supported.

## 5. Dependencies

- [ ] Review whether each new dependency is necessary for the change.
- [ ] Check whether existing project functionality can meet the requirement without adding a dependency.
- [ ] Consider the dependency's maintenance status, compatibility, and security implications.
- [ ] Confirm that dependency changes are documented and configured appropriately.

## 6. Merge Pre-flight & Mechanics

Before merging workflow-touching or fork pull requests, verify the merge mechanics documented in [Pull Request Review Guide](pull-request-review.md#troubleshooting):
- [ ] If the PR modifies `.github/workflows/*`, ensure your `gh` token has `workflow` scope (`gh auth refresh -h github.com -s workflow`) to avoid 403 `BLOCKED`.
- [ ] If the PR is from a fork, approve any first-time CI run held in `action_required` (`gh api -X POST repos/BistaDinesh03/critique/actions/runs/<id>/approve`) so the required `test` check runs.
- [ ] If branch protection reports `BEHIND` (`strict: true`), follow the update branch → approve run → wait for green `test` on the new head → merge sequence.

## Labeling a good first issue

Use the label only when all of these are true:

- The change fits in one or two files or one clearly bounded test.
- The issue names the relevant files and gives a reproducible starting point.
- Acceptance criteria describe observable results.
- A contributor can run a focused check locally without production access.
- The work needs no prior architectural decisions and should take under two hours.
- No one has claimed the issue and no open PR already addresses it.

A missing API parameter in a reference table is a good fit. A new authentication system or a change requiring a migration across services is not. Split larger work into independently verifiable issues before labeling it.
