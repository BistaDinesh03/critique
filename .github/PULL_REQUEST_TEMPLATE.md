## Summary

<!-- Briefly describe what this PR does and why. -->

## Changes

<!-- List the key changes made. -->

## Testing

<!-- How did you verify these changes? -->

- [ ] Ran `GITHUB_CLIENT_ID=ci-test-client-id python -m pytest tests/ -q` in `backend/` (PowerShell: set `$env:GITHUB_CLIENT_ID = "ci-test-client-id"` first)
- [ ] Ran relevant frontend render tests
- [ ] Ran `git diff --check`

## Checklist

- [ ] My changes are focused and do not include unrelated modifications.
- [ ] I have added or updated tests where appropriate.
- [ ] I have updated documentation if needed.
- [ ] No secrets, credentials, or debug artifacts are included.
- [ ] The PR targets the `main` branch.

## Related Issues

<!-- Link any related issues: Closes #123, Fixes #456 -->

## Notes for Reviewers

<!-- Anything reviewers should pay special attention to? -->

For frontend changes, review the [JavaScript conventions](../docs/frontend-style-guide.md).
