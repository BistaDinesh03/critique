# Your First Contribution to Critique

Welcome! This guide walks you through making your first contribution to Critique, from finding an issue to opening a pull request.

## What is Critique?

Critique is an open-source platform where builders share their projects and receive honest, structured feedback from real people. Instead of vague "looks good" comments, Critique lets you ask one specific question about your project and collect real answers.

- **Website:** https://critique.page
- **Repository:** https://github.com/BistaDinesh03/critique
- **License:** MIT

## Finding an Issue

1. Browse the [`good first issue` label](https://github.com/BistaDinesh03/critique/labels/good%20first%20issue).
2. Read the problem, acceptance criteria, and comments. Skip anything assigned, claimed in a comment, or attached to an open pull request.
3. Comment on the issue saying you would like to work on it. A maintainer will confirm availability.
4. Ask questions in the issue or in [issue #1](https://github.com/BistaDinesh03/critique/issues/1). No question is too small.

### Finding beginner-friendly issues

Browse the live [`good first issue` label](https://github.com/BistaDinesh03/critique/labels/good%20first%20issue) to find current beginner-friendly tasks.

Before starting, verify that the issue is open and unclaimed. Check its comments and confirm that no other contributor is already working on it.

## Setting Up

### Prerequisites

- Python 3.11+
- Git
- Node.js 18+ (optional; required for frontend-render tests)

Frontend-render tests are skipped when Node.js is not installed or `node` is not available on your `PATH`. See [troubleshooting.md](troubleshooting.md#2-running-tests) for help.

For the canonical fork, clone, virtual environment, and dependency installation steps, follow the [Contributor Onboarding Guide](contributing-start.md).

For a quick local run, use `python scripts/quickstart.py` (`py scripts/quickstart.py` on Windows).

### Run the backend

```bash
cd backend
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000. Authentication providers are optional for local browsing.

### Run tests

```bash
cd backend
GITHUB_CLIENT_ID=ci-test-client-id python -m pytest tests/ -q
```

On Windows PowerShell:

```powershell
cd backend
$env:GITHUB_CLIENT_ID='ci-test-client-id'
python -m pytest tests/ -q
```

See the [Test Coverage Map](test-coverage-map.md) to find the focused test files for a specific page or route.

## Making Changes

1. Create a branch from `main`:

   ```bash
   git checkout -b fix/your-change-name
   ```

2. Make your changes.
3. Add or update tests.
4. Run the test suite.
5. Check for trailing whitespace:

   ```bash
   git diff --check
   ```

## Submitting a Pull Request

1. Push your branch to your fork:

   ```bash
   git push origin fix/your-change-name
   ```

2. Open a pull request against `main`.
3. Fill out the PR template.
4. Wait for review. Maintainers will provide feedback.

### What to include in your PR

- A clear description of what changed and why.
- Tests for new functionality.
- Updated documentation if needed.
- No secrets, credentials, or debug artifacts.

## Getting Help

- Comment on the issue you're working on.
- Ask in [GitHub Discussions](https://github.com/BistaDinesh03/critique/discussions) or [issue #1](https://github.com/BistaDinesh03/critique/issues/1).
- Read [CONTRIBUTING.md](../CONTRIBUTING.md) for full guidelines.
- Read [SECURITY.md](../SECURITY.md) for vulnerability reporting.
