# Frontend JavaScript conventions

Use camelCase for variables and functions, and descriptive verbs for event handlers such as `handleSubmit`. Keep constants that represent fixed configuration in uppercase.

Prefer `getElementById` or a scoped `querySelector` for existing elements. Build user-provided text with `textContent`, not HTML interpolation. Use `addEventListener` for new event handlers and keep state changes in small functions. Prevent duplicate submissions while a request is in flight.

Use native buttons and labels, preserve keyboard focus, and announce errors with an appropriate live region or `role="alert"`. Do not rely on color alone. Check keyboard interaction and reduced motion where relevant.

Add focused frontend render tests under `backend/tests/` using the existing Node harness. Cover success and error states, and run the tests listed in [CONTRIBUTING](../CONTRIBUTING.md).
