# Visual Regression Testing

Critique uses Playwright (Python) with Chromium for visual regression tests.

## Run locally

```bash
cd backend
pip install -r requirements-test.txt
python -m playwright install chromium
python -m pytest tests/test_visual_regression.py -q
```

## Generate initial baselines

Baselines are not created automatically. Run the suite with
`GENERATE_VISUAL_BASELINES=1` to create missing baseline files, then review
each new image before committing.

**Important:** This flag only creates baselines when they don't exist. It does not
overwrite existing baselines.

## Update baselines after intentional UI changes

To update a baseline after an intentional UI change, you must first remove the
existing baseline file, then regenerate it with `GENERATE_VISUAL_BASELINES=1`.

### Safe workflow for updating a single baseline

For Linux/macOS:
```bash
# Remove the existing baseline file
rm tests/visual_baselines/homepage_375.png

# Regenerate the baseline
GENERATE_VISUAL_BASELINES=1 python -m pytest tests/test_visual_regression.py::test_homepage_screenshot_regression -q

# Review the changes before committing
git diff -- tests/visual_baselines/homepage_375.png
```

For Windows PowerShell:
```powershell
# Remove the existing baseline file
Remove-Item tests/visual_baselines/homepage_375.png

# Set the environment variable and regenerate the baseline
$env:GENERATE_VISUAL_BASELINES = "1"
python -m pytest tests/test_visual_regression.py::test_homepage_screenshot_regression -q

# Review the changes before committing
git diff -- tests/visual_baselines/homepage_375.png
```

**Important:**
- Only update the specific baselines affected by your changes
- Review the regenerated PNG carefully to ensure it matches your expectations
- Commit only the affected baseline files, not any `*_actual.png` files
- Never delete all baselines and regenerate them at once

## Run a single test

```bash
python -m pytest tests/test_visual_regression.py::test_homepage_screenshot_regression -q
```

## Responsive assertions

The tests assert no horizontal overflow at 375, 496, 511, 768, 1024, 1280, and 1440px.

## CI artifacts

On failure, actual screenshots are uploaded as `playwright-report` artifacts.
