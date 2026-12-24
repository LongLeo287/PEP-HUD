# SignPath.io Open-Source Code Signing Setup & Application Guide

This document contains:
1. Ready-to-submit application answers for the **SignPath Foundation Free Open-Source Code Signing** program (<https://signpath.org/projects/open-source>).
2. A concise 4-step setup guide to activate automated Authenticode signing in [`.github/workflows/release.yml`](../.github/workflows/release.yml) starting with **`v1.1.0`** (while keeping `v1.0.x` releases 100% unaffected when `SIGNPATH_ENABLED` is unset or `false`).

---

## Pre-Submission Checklist

Before submitting the application at <https://signpath.org/projects/open-source>, verify:

- [ ] This branch is merged and pushed to `main` on `https://github.com/LongLeo287/PEP-HUD` so [`CODE_SIGNING_POLICY.md`](../CODE_SIGNING_POLICY.md), [`README.md`](../README.md), and [`README.en.md`](../README.en.md) are publicly visible.
- [ ] At least one official release (`v1.0.0` / `v1.0.1`) is already published on [GitHub Releases](https://github.com/LongLeo287/PEP-HUD/releases) in the same Portable `.zip` format (`PEP-HUD.exe`) that will be signed.
- [ ] Mandatory 2FA / MFA is active on GitHub account `LongLeo287`.
- [ ] The website <https://pep-hud.vercel.app> and GitHub README clearly describe PEP HUD's read-only functionality and link to the releases and license.

---

## Part 1: SignPath Open-Source Application Template

Apply at: **<https://signpath.org/projects/open-source>**

Copy and paste the fields below directly into the SignPath Foundation application form:

| Field | Value to Enter |
| --- | --- |
| **Project Name** | `PEP HUD` |
| **Project Website / Landing Page** | `https://pep-hud.vercel.app` |
| **Source Code Repository URL** | `https://github.com/LongLeo287/PEP-HUD` |
| **Download / Releases URL** | `https://github.com/LongLeo287/PEP-HUD/releases` |
| **Open-Source License** | `GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)` — OSI-approved, strictly non-commercial, no dual-licensing, no proprietary code |
| **Code Signing Policy URL** | `https://github.com/LongLeo287/PEP-HUD/blob/main/CODE_SIGNING_POLICY.md` |
| **Build System / CI Platform** | `GitHub Actions (public windows-latest runners, .github/workflows/release.yml)` |
| **Target Platforms & Binaries to Sign** | `Windows x64 — only two first-party PyInstaller-built executables: latin/PEP-HUD.exe and cjk/PEP-HUD.exe (staged as a compact ZIP artifact; third-party DLLs, ONNX models, and open-source fonts are never re-signed)` |
| **Maintainer / Committers / Reviewers / Approvers** | `LongLeo287 (GitHub & SignPath MFA/2FA enabled)` |

### Project Description (copy-paste)

> PEP HUD is a free, open-source (`AGPL-3.0-or-later`), pure-native Windows overlay and session tracker for the game *Petit Planet*. Built without Electron or WebView2, it displays an unobtrusive 3-row status bar and activity card tracking catches, insects, shore creatures, gathering items, stamina, coins, and per-UID daily history across 15 languages. It ships as two portable Windows x64 archives (Standard/Latin and Extended/CJK) with offline CPU-based PP-OCRv5 ONNX models (`Apache-2.0`), open-source fonts (`SIL OFL 1.1`), and local `./data/` storage. All builds are produced transparently on public GitHub Actions `windows-latest` runners from tagged source commits (`v*`).

### Why PEP HUD Is Strictly Read-Only & Free of Malware (copy-paste)

> PEP HUD is strictly 100% read-only by design and contains zero malware, adware, or telemetry:
> - It NEVER reads or writes game process memory, NEVER injects DLLs or hooks game processes, NEVER modifies game files, and NEVER sends synthetic mouse/keyboard input or automates gameplay.
> - It only observes visible game frames via the standard Windows Graphics Capture (WGC) API and runs offline ONNX text recognition locally on the CPU.
> - Zero analytics or user data leave the user's machine; all settings and history live locally in `./data/`. The only outbound network call is an explicit, read-only HTTPS check against GitHub Releases (`github.com/LongLeo287/PEP-HUD`) for optional updates verified via `SHA256SUMS.txt`.
> - Every release runs an automated privacy/copyright scanner (`tools/privacy_audit.py`), offline catalog verification (`verify_release.ps1`), and isolated portable smoke tests (`tools/smoke_portable.py`) on public GitHub Actions logs.
> - Only our two first-party `PEP-HUD.exe` binaries (Standard/Latin and Extended/CJK) are submitted to SignPath via a compact staging ZIP (`packaging/signpath-artifact-config.xml`); third-party DLLs, models, and fonts are never re-signed.

---

## Part 2: 4-Step Post-Approval Configuration Guide (for `v1.1.0+`)

Once SignPath Foundation approves the application and provisions your SignPath.io organization:

### Step 1 — Create the Project & Artifact Configuration
1. Sign in to **SignPath.io** (ensure MFA/2FA is enabled on your SignPath user).
2. Create (or open) the project with slug **`pep-hud`**.
3. Go to **Project `pep-hud` → Artifact Configurations → Add Artifact Configuration**:
   - **Name:** `Portable Executables`
   - **Slug:** `portable-executables`
   - **Artifact Configuration XML:** Upload or paste the exact contents of [`packaging/signpath-artifact-config.xml`](../packaging/signpath-artifact-config.xml) (validated against `https://app.signpath.io/Web/artifact-configuration/v1.xsd`).
   - This signs **only** `latin/PEP-HUD.exe` and `cjk/PEP-HUD.exe` inside the lightweight (~15–25 MB) staging artifact uploaded from GitHub Actions instead of uploading ~290 MB of third-party DLLs and OCR models.

### Step 2 — Create the `release-signing` Policy (Manual Approval)
1. Go to **Project `pep-hud` → Signing Policies → Add Signing Policy**:
   - **Name:** `Release Signing`
   - **Slug:** `release-signing`
   - **Certificate / Signing Key:** Select the **SignPath Foundation** open-source Authenticode certificate provisioned for PEP HUD.
   - **Default Artifact Configuration:** `portable-executables`
   - **Approval Workflow:** Require **Manual Approval** by Approver **`LongLeo287`** before signing.
   - **Trusted Build Origin:** Restrict to the GitHub Actions Connector linked to `https://github.com/LongLeo287/PEP-HUD` (and official release tags/workflow `.github/workflows/release.yml`).

### Step 3 — Configure the GitHub Actions Connector & Submitter Token
1. In SignPath, open **Configuration → Connectors / GitHub Actions** and connect repository `LongLeo287/PEP-HUD`.
2. Create a dedicated **CI User / Submitter** (or assign the GitHub Actions submitter role) with **Submit signing request** permission on project `pep-hud` / policy `release-signing` (do **not** grant Approver permissions to the CI token).
3. Generate the **SignPath API Token** for that submitter user and copy both:
   - The **API Token** (`SIGNPATH_API_TOKEN`)
   - Your **Organization ID** (`SIGNPATH_ORGANIZATION_ID` — GUID shown under SignPath Organization Settings).

### Step 4 — Configure GitHub Repository Secrets & Variables
In GitHub, open **`LongLeo287/PEP-HUD` → Settings → Secrets and variables → Actions**:

1. Under **Secrets → Repository secrets**, add:
   - `SIGNPATH_API_TOKEN` = `<SignPath submitter API token>`
   - `SIGNPATH_ORGANIZATION_ID` = `<SignPath organization GUID>` *(also accepted as a Repository Variable if preferred, though storing as a Secret is recommended)*
2. Under **Variables → Repository variables**, add when ready to enable signing for **`v1.1.0`**:
   - `SIGNPATH_ENABLED` = `true` *(keep unset or `false` during `v1.0.x` releases so CI publishes normally without requiring SignPath credentials)*
   - Optional slug overrides (omit if you used the defaults above):
     - `SIGNPATH_PROJECT_SLUG` *(default: `pep-hud`)*
     - `SIGNPATH_SIGNING_POLICY_SLUG` *(default: `release-signing`)*
     - `SIGNPATH_ARTIFACT_CONFIGURATION_SLUG` *(default: `portable-executables`)*

---

## Part 3: Release Day Workflow (`v1.1.0+`)

When `SIGNPATH_ENABLED` is `true` and you push a release tag (e.g. `git tag v1.1.0 && git push origin v1.1.0`):

1. GitHub Actions (`windows-latest`) runs `setup_ocr.ps1 -IncludeCjk`, `verify_release.ps1`, and builds both `latin` and `cjk` portable editions.
2. The workflow stages only `latin/PEP-HUD.exe` and `cjk/PEP-HUD.exe` into a compact artifact (`pep-hud-unsigned-executables`, 1-day retention) and submits it via `signpath/github-action-submit-signing-request@v3`.
3. The workflow pauses (`wait-for-completion: true`, 30-minute timeout). Sign in to **SignPath.io**, inspect the signing request origin/commit, and click **Approve**.
4. Once signed, GitHub Actions automatically:
   - Downloads and extracts the signed `latin/PEP-HUD.exe` and `cjk/PEP-HUD.exe`.
   - Verifies both executables with `Get-AuthenticodeSignature` (`Status -eq 'Valid'`).
   - Replaces `PEP-HUD.exe` in both staged portable bundles, repackages both final Portable `.zip` archives, and regenerates `dist/SHA256SUMS.txt` via `tools/build_portable.ps1 -Edition all -RepackageOnly`.
   - Runs `tools/smoke_portable.py` on the final signed ZIP archives.
   - Publishes the two signed ZIPs and `SHA256SUMS.txt` to GitHub Releases.
