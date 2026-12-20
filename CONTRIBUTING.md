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
  **Home Assistant 2026.11.0** (`hacs.json`). The minimum test harness is still
  pinned to Home Assistant 2024.7; upgrading it to the runtime floor is a follow-up.

## Dev setup & checks
```bash
# from the repo root
pip install -r requirements_test.lock  # current HA 2026.8 / Python 3.14 stack
ruff check custom_components tests
pytest --cov=custom_components.frame_curator --cov-fail-under=68
```

`requirements_test.txt` contains the direct test tools. The generated
`requirements_test.lock` pins the current stable test stack. The parallel
`requirements_test_minimum.lock` pins an older Home Assistant 2024.7 / Python
3.12 test harness. It is not the runtime floor (2026.11.0 since 2.0.0); raising
it to match is a follow-up. Regenerate them intentionally with:

```bash
uv pip compile --python-version 3.14.2 requirements_test.txt -o requirements_test.lock
uv pip compile --python-version 3.12 requirements_test_minimum.txt -o requirements_test_minimum.lock
```

CI runs Ruff once and pytest against both compatibility lines, plus **hassfest**
and **HACS** validation. Pytest permits only loopback and Unix-domain
socket connections, so tests cannot contact a real TV or an internet endpoint.

### Pull requests and auto-merge

`main` accepts changes only through a pull request that is up to date with
`main`. Each pull request needs one approval (normally from Pullfrog) and six
passing checks: Ruff, Card, both Pytest jobs, hassfest, and HACS. The Auto-merge
workflow uses the `cfoucher-bot` App to merge Dependabot's minor, patch, and
SHA-only GitHub Actions updates. Major updates wait for a manual merge.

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
