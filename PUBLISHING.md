# Publishing MSMD to PyPI

MSMD is published as **msmd-ai** (the name `msmd` was already taken). The command people type
is still `msmd`.

A GitHub Action (`.github/workflows/publish.yml`) builds and uploads it whenever you publish a
GitHub release. It uses PyPI's trusted publishing, so there's no API token to make or store.

## One-time setup on PyPI

Do this once, before the first release:

1. Sign in at https://pypi.org (make an account if you don't have one).
2. Open https://pypi.org/manage/account/publishing/ and, under "Add a new pending publisher",
   choose **GitHub** and fill in:

   | Field | Value |
   | --- | --- |
   | PyPI Project Name | `msmd-ai` |
   | Owner | `Yuvi42bit` |
   | Repository name | `msmd-ai` |
   | Workflow name | `publish.yml` |
   | Environment name | `pypi` |

3. Click "Add". The first release creates the project on PyPI.

Optional: on GitHub, Settings > Environments > `pypi` (it appears after the first run), add
yourself as a required reviewer, so each upload waits for your OK.

## Every release

1. Set the new version in `msmd/__init__.py` (`__version__ = "1.2.0"`). PyPI never accepts the
   same version twice.
2. Merge `msmd-dev` into `main` and push. (The one-line installer downloads `install.ps1` from
   `main`.)
3. On GitHub, open **Releases > Draft a new release**. Under "Choose a tag", type the version
   with a `v` in front (`v1.2.0`) and pick "Create new tag on publish", with `main` as the
   target. Add a title and notes, then click **Publish release**.
4. Watch it in the **Actions** tab. In about a minute it's on https://pypi.org/project/msmd-ai/

The Action stops if the tag doesn't match `__version__`, so a typo can't publish the wrong
version. You can also run it by hand: Actions > Publish to PyPI > Run workflow.

After that, everyone gets the new version from the install line, `msmd update`,
`uv tool install msmd-ai` or `pipx install msmd-ai`.

## Build and check by hand

To see what would be uploaded:

```
uv build
uvx twine check dist/*
```

This makes `dist/msmd_ai-<version>-py3-none-any.whl` and `dist/msmd_ai-<version>.tar.gz`.

## The installer and PyPI

`install.ps1` installs `msmd-ai` from PyPI. If PyPI doesn't have it (before the first release,
or if PyPI is down), it installs the newest code on the `main` branch on GitHub instead. To try
another branch:

```
$env:MSMD_SOURCE = "https://github.com/Yuvi42bit/msmd-ai/archive/refs/heads/msmd-dev.zip"
irm https://raw.githubusercontent.com/Yuvi42bit/msmd-ai/msmd-dev/install.ps1 | iex
```
