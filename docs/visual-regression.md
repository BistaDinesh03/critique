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
`GENERATE_VISUAL_BASELINES=1` to create **missing** baseline files, then review
each new image before committing.

The flag only applies when a baseline file does not exist yet: the freshly
captured `*_actual.png` is renamed into place. It never overwrites a baseline
that is already there.

## Update baselines after intentional UI changes

`GENERATE_VISUAL_BASELINES=1` does not overwrite existing baselines. For a
viewport whose baseline exists, the new screenshot is compared against that
file and a difference above the threshold fails the test, so rerunning with the
flag leaves the old PNG untouched.

To update one baseline, remove it first, then regenerate it with the flag. The
naming pattern is `<page>_<viewport>.png`, for example `homepage_375.png`:

```bash
cd backend
rm tests/visual_baselines/homepage_375.png
GENERATE_VISUAL_BASELINES=1 python -m pytest tests/test_visual_regression.py::test_homepage_screenshot_regression -q
git diff -- tests/visual_baselines/homepage_375.png
```

PowerShell:

```powershell
cd backend
Remove-Item tests/visual_baselines/homepage_375.png
$env:GENERATE_VISUAL_BASELINES = "1"
python -m pytest tests/test_visual_regression.py::test_homepage_screenshot_regression -q
Remove-Item Env:\GENERATE_VISUAL_BASELINES
git diff -- tests/visual_baselines/homepage_375.png
```

Then open the regenerated PNG and check it shows the intended change, and
commit only the baseline(s) you changed.

If the UI change affects several viewports, remove each affected baseline before
the run. A failure on a viewport you did not intend to change is a real
difference, not a stale baseline. Do not delete or regenerate every baseline to
make a run pass.

## Run a single test

```bash
python -m pytest tests/test_visual_regression.py::test_homepage_screenshot_regression -q
```

## Responsive assertions

The tests assert no horizontal overflow at 375, 496, 511, 768, 1024, 1280, and 1440px.

## CI artifacts

On failure, actual screenshots are uploaded as `playwright-report` artifacts.
