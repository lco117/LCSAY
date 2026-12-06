# Code signing policy

Windows binaries of LCSAY (`LCSAY.exe`, the portable `LCSAY-<version>-win64-Portable.exe`
and the installer `LCSAY-<version>-win64-Setup.exe`) are signed with a code signing
certificate provided by the SignPath Foundation.

> Free code signing provided by [SignPath.io](https://signpath.io), certificate by
> [SignPath Foundation](https://signpath.org)

*Status: application pending. Until the certificate is issued, release binaries are not
Authenticode-signed; the update packages are still protected by LCSAY's own detached
signature (see [Update signatures](#update-signatures) below).*

## What is signed

Only binaries built from this repository, by the automated GitHub Actions workflow
[`release.yml`](.github/workflows/release.yml), from a version tag (`v*`) on `master`:

- `LCSAY.exe` (the PyInstaller launcher inside the release zip and the installer)
- `LCSAY-<version>-win64-Portable.exe`
- `LCSAY-<version>-win64-Setup.exe`

Third-party libraries bundled in the package (Python, Qt, onnxruntime and the others listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) are **not** re-signed with this certificate;
they are shipped as their upstream projects built them.
Nothing is ever signed from a developer's machine, and no binary that was not produced by the
workflow above is submitted for signing.

## Team roles

LCSAY is currently maintained by a single person, who holds all roles. The roles will be split
as soon as more maintainers join.

| Role | Who |
|---|---|
| Authors (may commit without review) | [@lco117](https://github.com/lco117) |
| Reviewers (review contributions from non-committers) | [@lco117](https://github.com/lco117) |
| Approvers (approve each signing request) | [@lco117](https://github.com/lco117) |

Every signing request is approved manually by an Approver after checking that the tag, the
commit and the workflow run match the release that is being published.
All team members use multi-factor authentication for GitHub and SignPath.

## Privacy policy

LCSAY runs speech recognition locally: **microphone and speaker audio never leave the machine**.
The program does connect to the network in the cases below; the full list of what is sent, where it
is stored and how to turn each part off is in [docs/PRIVACY.md](docs/PRIVACY.md)
(中文: [docs/PRIVACY_CN.md](docs/PRIVACY_CN.md)):

- the translation service you configure (recognized text is sent to it);
- the update check and download (GitHub, its mirrors and a relay);
- the model and runtime downloads you start yourself, each pinned by SHA-256;
- anonymous usage statistics, listed field by field in [docs/TELEMETRY_EN.md](docs/TELEMETRY_EN.md),
  which is shown as an option on the installer's "Select Additional Tasks" page and can be turned
  off there or later on the General & about page.

Third-party services you choose to use (for example DeepL or Google Translate with your own API key)
apply their own privacy policies.

## Update signatures

Independently of Authenticode, every release publishes `SHA256SUMS.txt` together with a detached
Ed25519 + ML-DSA-87 signature (`SHA256SUMS.txt.sig`). LCSAY's built-in updater refuses any update
that does not verify against the public keys compiled into the program. This is described in
[docs/RELEASE.md](docs/RELEASE.md).

## Reporting a problem

If you believe a signed binary violates this policy, or you found a security issue, follow
[SECURITY.md](SECURITY.md).
