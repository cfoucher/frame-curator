# Security policy

## Supported versions

Security fixes are applied to the latest released version of Frame Curator.
Please update before reporting a problem that may already be fixed.

## Trust boundaries

- Any authenticated Home Assistant user, admin or not, can call every Frame
  Curator action. This includes deleting photo files, purging, restoring, and
  importing. Automations and scripts run without a user.
- Saving or updating a saved rotation from a frame checks permission to
  control that frame. Renaming and deleting a saved rotation do not.
- A client key can read every image, thumbnail, and tag in the shared Library.
  It grants no write access.
- For URL uploads, `upload_art` trusts Home Assistant's `allowlist_external_urls`.
  It checks the original URL and each redirect against that list.

Keep Home Assistant accounts limited to trusted people. Do not give untrusted
accounts dashboards that expose these controls.

## Reporting a vulnerability

Please report vulnerabilities privately through
[GitHub Security Advisories](https://github.com/cfoucher/frame-curator/security/advisories/new).
Include the affected integration and Home Assistant versions, reproduction
steps, and the expected impact. Do not include TV tokens, API keys, client
keys, private URLs, or other secrets in logs or screenshots.

If private reporting is unavailable, open a public issue containing no sensitive
details and ask the maintainer for a private contact channel.
