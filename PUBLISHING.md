# Publishing MSMD to PyPI

MSMD is published as **msmd-ai** (the name `msmd` was already taken). The command people type
is still `msmd`. Nothing has been published yet.

## Before every release

1. Set the new version in `msmd/__init__.py` (`__version__ = "..."`). PyPI never accepts the
   same version twice.
2. Merge `msmd-dev` into `main`: the one-line installer downloads `install.ps1` from `main`.

## Build and check

```
pip install build twine
python -m build
twine check dist/*
```

This makes `dist/msmd_ai-<version>-py3-none-any.whl` and `dist/msmd_ai-<version>.tar.gz`.

## Try it on TestPyPI first

1. Make an account at https://test.pypi.org and an API token.
2. `twine upload --repository testpypi dist/*`
3. On a clean Windows PC (with uv installed), install it from there and try it:

   ```
   uv tool install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ msmd-ai
   msmd
   ```

## Publish for real

1. Make an account at https://pypi.org and an API token (Account settings, API tokens).
2. `twine upload dist/*`

After that, anyone can install with the one line in the README, or `uv tool install msmd-ai`
or `pipx install msmd-ai`.

## Test the installer before publishing

`install.ps1` installs `msmd-ai` from PyPI by default. To try it before then, point it at a
branch on GitHub:

```
$env:MSMD_SOURCE = "https://github.com/Yuvi42bit/msmd-ai/archive/refs/heads/msmd-dev.zip"
irm https://raw.githubusercontent.com/Yuvi42bit/msmd-ai/msmd-dev/install.ps1 | iex
```
