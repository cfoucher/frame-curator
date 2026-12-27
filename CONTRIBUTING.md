# Contributing

Thanks for your interest in improving **Frame Curator**!

## Before you start
- Read [`CONTEXT.md`](CONTEXT.md) for the domain terms and the decision records
  in [`docs/adr/`](docs/adr/).
- Read [`ARCHITECTURE.md`](ARCHITECTURE.md) - it explains the module layout, the
  SQLite data model, the key control flows, and **why** the TV‑API fallback logic
  exists. The Samsung Art Mode API is undocumented and varies by model/firmware,
  so prefer *adding* a guarded path over removing one.
- This is a config-entry-only integration (no YAML). Its runtime minimum is
  **Home Assistant 2026.11.0** (`hacs.json`). CI tests that release and the
  latest stable release pinned in `requirements_test.txt`.

## Dev setup & checks
Both test targets require Python 3.14.2 or later. Use a fresh Python 3.14
environment for each lock. For the latest stable target:

```bash
# Run from the repository root.
test_env="$(mktemp -d)"
python3.14 -m venv "$test_env"
"$test_env/bin/python" -m pip install -r requirements_test.lock
"$test_env/bin/ruff" check custom_components tests tools .github/upstream-sync
"$test_env/bin/python" -m pytest --cov=custom_components.frame_curator --cov-fail-under=68
node --test "tests/js/*.test.mjs"
```

Repeat with a fresh environment and `requirements_test_minimum.lock` for the
runtime floor. The two `.txt` inputs pin each HA release and its frontend
dependency. `requirements_test_common.txt` lists the shared test tools and
integration dependencies. When changing HA releases, check the requirements in
their frontend, discovery, and Wake on LAN manifests before regenerating:

```bash
uv pip compile --python-platform linux --python-version 3.14.2 requirements_test.txt -o requirements_test.lock
uv pip compile --python-platform linux --python-version 3.14.2 requirements_test_minimum.txt -o requirements_test_minimum.lock
```

CI runs Ruff and the Node tests once. It runs the full Python suite for both HA
releases. The **Validate** workflow runs **hassfest** and **HACS** checks.
Feature branches run CI through their pull requests. Direct `main` pushes also
run CI.

Run the writer suites on Linux with the pytest temporary directory on ext4.
The storage fixture in `tests/test_primary_writer.py` skips on other
filesystems. The restart suites skip on non-Linux platforms. CI uses
`--strict-skips` and allows only the restart child test, which the restart
fixture runs in a subprocess.
Use Node 24 for the card tests, as CI does.

The fixtures in `tests/ha_fixtures.py` start real HA instances with temporary
config directories and loopback HTTP and WebSocket listeners. The tests
simulate external services and block external DNS and socket connections.
If HA tries to install a missing integration dependency during a test, the
fixture fails and names the requirement to add to the lock.

### Pull requests and auto-merge

A branch name must not contain `tags/` or end in `tags`. HACS removes the text
`tags/` from download URLs (`async_download_file` in its `base.py`). For a
branch such as `feat/manager-photos-tags`, the URL of `hacs.json` then gives a
404, and the `HACS` check reports an invalid `hacs.json`.

`main` accepts changes only through a pull request that is up to date with
`main`. Each pull request needs one approval (normally from Pullfrog) and seven
passing checks: `Ruff`, `Card (node --test)`, `Pytest (minimum supported HA)`,
`Pytest (latest stable HA)`, `hassfest`, `HACS`, and
`Check upstream sync paths`. GitHub accepts a skip for the last check. The Auto-merge workflow
uses the `cfoucher-bot` App to merge Dependabot's minor, patch, and SHA-only
GitHub Actions updates. Major updates wait for a manual merge.

GitHub disables scheduled workflows in public repositories after 60 days
without repository activity. If Auto-merge stops, re-enable it in the Actions
tab and select **Run workflow** once (or run `gh workflow run dependabot.yml`).

To use `cfoucher-bot` in another repository:

Use `main` as the default branch. Enable Actions, merge commits, and
auto-merge. Configure Dependabot for `github-actions` in
`.github/dependabot.yml`. Set up Pullfrog for automatic reviews. Confirm that
the App has write access to Contents, Pull requests, and Workflows.

1. In GitHub, go to **Settings → Applications → cfoucher-bot → Configure**.
   Add the repository to the App installation.
2. Add the Actions secrets `CFOUCHER_BOT_CLIENT_ID` (the App's Client ID) and
   `CFOUCHER_BOT_PRIVATE_KEY` (the private key). The key lives only in Actions
   secrets. If you do not have a copy, generate a new key in the App settings.
   Add the downloaded key to the secret, then delete the PEM file.
3. Copy `tools/dependabot_automerge.py`, `tests/test_dependabot_automerge.py`,
   and `.github/workflows/dependabot.yml`.
   Set a ruleset that requires a review and the repository's checks.
4. Run Auto-merge once and confirm that the App token step succeeds.

If a private key is exposed, generate a new key. Update the
`CFOUCHER_BOT_PRIVATE_KEY` secret in every repository that uses the App.
Then delete the old key in the App settings and delete the downloaded PEM
file.

### Coverage gate

The initial measured floor is **68%** and must not be lowered to make a change
pass. Raise it as behavior tests land: first 75%, then 85%, and finally above
95%, which is the Home Assistant
[Silver test-coverage target](https://developers.home-assistant.io/docs/core/integration-quality-scale/rules/test-coverage/).
Prioritize public Home Assistant seams (actions, config flows, entities, media,
and authenticated views) over tests coupled to private helpers.

### Conventions
- Keep new code in the style of the surrounding file.
- Bump `manifest.json` `version` for user‑facing changes.
- The version tests read `manifest.json`. A release does not need a separate
  version edit in the tests.
- Manifest keys must be ordered `domain`, `name`, then alphabetical (hassfest).
- Add/adjust a test under `tests/` when you change pure logic (config/options
  flow, migration, helpers, DB, image processing).
- Don't touch the connection/resilience layer in `api.py` without a clear reason
  and, ideally, real‑TV validation.
- Keep commit authorship tied to the human contributor. Do not add AI-tool
  `Co-Authored-By` trailers, AI session URLs, or similar generated-tool metadata
  to commit messages. Maintainers may remove such metadata when squashing a PR.

## Reporting bugs / requesting features
Use the issue templates. For bugs, include your TV model/year and HA version, and
turn on **Verbose debug logging** (integration options → Advanced) before
capturing logs filtered by `frame_curator`.

## Upstream sync
The [pinned `upstream-sync` issue](https://github.com/cfoucher/frame-curator/issues?q=is%3Aissue+is%3Aopen+label%3Aupstream-sync)
records which upstream commits the weekly workflow reviews and why it ports or
skips them. Pullfrog puts relevant changes in one PR for maintainer review.
The workflow never auto-merges the PR.

The workflow uses the newest trusted `<!-- upstream-sync last=<full-sha> -->`
marker. It trusts the issue body, comments from owners, members or
collaborators, and comments from `pullfrog[bot]` with the heading
`## Upstream sync result`. It ignores markers in quotes and fenced code
blocks.

To review an earlier range again, add a new comment on the tracking issue as
an owner, member or collaborator. On its own line, paste the marker above
with the full 40-character SHA of the last upstream commit to keep as reviewed.
Do not quote the line or put it in a code block.

GitHub disables scheduled workflows in public repositories after 60 days
without repository activity. In **Actions**, select **Upstream sync**, then
**Enable workflow**. Use **Run workflow** (`workflow_dispatch`) to catch up:
the range from the marker covers all upstream commits missed during the pause.

### Prerequisites

- The `sync` job uses `opencode-go/deepseek-v4.1-flash`. The OpenCode workspace
  opt-in for DeepSeek (China hosting) is off by default. Enable it in the
  OpenCode workspace settings so the agent can start. See
  [Pullfrog's OpenCode provider docs](https://pullfrog.com/docs/providers#opencode-zen-and-opencode-go).
- If the repository's **Model** card in the Pullfrog console stores a model,
  it overrides the workflow's `model:` input. Click **Reset** on that card so
  each workflow uses its own `model:`. PR reviews use `opencode-go/hy4-flash`
  through [pullfrog.yml](.github/workflows/pullfrog.yml).

## Brand logo
Since **Home Assistant 2026.3**, custom integrations ship their own brand images
locally — no `home-assistant/brands` PR needed. They live in the integration's
**`brand/`** folder and HA serves them (taking priority over the CDN):

```
custom_components/frame_curator/brand/
├── icon.png       # 256×256
├── icon@2x.png    # 512×512
├── logo.png       # 256×256 (the same square icon)
└── logo@2x.png    # 512×512
```
All four are generated from one square source with a LANCZOS downscale, kept on
their navy background (it reads on light and dark themes, so there are no
`dark_` variants). `custom_components/frame_curator/icon.png`
(640×640) is the README and `info.md` header image, and
`docs/images/social-preview.png` (1280×640) is uploaded by hand as the GitHub
social preview. Supported filenames also include `dark_icon.png`, `dark_logo.png`
and their `@2x` variants. The HACS `brands` check still validates the (legacy) brands
repo, so it stays in the `ignore:` list of `.github/workflows/validate.yml`.
