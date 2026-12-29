# chocolatey-packages

Automated Chocolatey package repository maintained via GitHub Actions.

## [qbittorrent-enhanced](https://community.chocolatey.org/packages/qbittorrent-enhanced)

![Chocolatey Version](https://img.shields.io/chocolatey/v/qbittorrent-enhanced)
![Chocolatey Downloads](https://img.shields.io/chocolatey/dt/qbittorrent-enhanced)

[Unofficial] qBittorrent Enhanced, based on qBittorrent

## [fastfetch](https://community.chocolatey.org/packages/fastfetch)

![Chocolatey Version](https://img.shields.io/chocolatey/v/fastfetch)
![Chocolatey Downloads](https://img.shields.io/chocolatey/dt/fastfetch)

Like neofetch, but much faster because written mostly in C.

## [NextTrace](https://community.chocolatey.org/packages/nexttrace)

![Chocolatey Version](https://img.shields.io/chocolatey/v/nexttrace)
![Chocolatey Downloads](https://img.shields.io/chocolatey/dt/nexttrace)

NextTrace, an open source visual route tracking CLI tool

## Automation Pipeline

Package updates are managed declaratively in [`packages.json`](packages.json) and executed by [`.github/workflows/publish-packages.yml`](.github/workflows/publish-packages.yml) on a 6-hour schedule (`17 */6 * * *`) or manual dispatch.

1. **Check (`ubuntu-latest`)**: Runs unit tests, queries GitHub Releases, verifies deduplication against both local `.nuspec` files and the Chocolatey Community Repository (including pending moderation), and resolves SHA256 checksums.
2. **Verify & Publish (`windows-latest`)**: Applies updates, runs `choco pack`, installs hermetically from the local `.nupkg`, executes package-specific smoke tests and uninstall verification via `scripts/Test-Package.ps1`, and pushes to Chocolatey using `secrets.CHOCO_API_KEY`.
3. **Commit Updates (`ubuntu-latest`)**: Commits only packages that passed verification and were successfully published.

### Configuration & Manual Triggers

- **Required Secret**: `CHOCO_API_KEY` (Chocolatey Community Repository API key).
- **Manual Dispatch (`workflow_dispatch`)**:
  - `package`: `all`, `fastfetch`, `nexttrace`, or `qbittorrent-enhanced`.
  - `dry_run`: Build, install, smoke-test, and uninstall without pushing or committing.
  - `force_test`: Re-test the current `.nuspec` version(s) without publishing.
- **Optional AI Failure Diagnosis**: Set repository variable `ENABLE_AI_DIAGNOSIS=true` (and optional `AI_API_KEY`, `AI_API_BASE`, `AI_MODEL` secrets/vars) to enable the `diagnose` job in [`.github/workflows/publish-packages.yml`](.github/workflows/publish-packages.yml), which opens or updates a `ci-failure` issue on workflow failures.
