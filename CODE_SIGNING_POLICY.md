# Code Signing Policy — PEP HUD

Free code signing provided by SignPath.io, certificate by SignPath Foundation.

> **Rollout Status:** SignPath Foundation open-source code signing is **planned / pending approval** for official releases starting from **`v1.1.0`** onwards. Current **`v1.0.x`** releases remain unsigned and are cryptographically verifiable via **`SHA256SUMS.txt`** and **GitHub Artifact Build Provenance Attestations** (`gh attestation verify`).

---

## 1. Project Overview & Open-Source Commitment

- **Project Name:** PEP HUD
- **Official Repository:** <https://github.com/LongLeo287/PEP-HUD>
- **Official Website:** <https://pep-hud.vercel.app>
- **Official Releases:** <https://github.com/LongLeo287/PEP-HUD/releases>
- **Security Policy:** [SECURITY.md](SECURITY.md)
- **License:** [GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)](LICENSE)

PEP HUD is a free, non-commercial, community-maintained, open-source project licensed strictly under the OSI-approved `AGPL-3.0-or-later` license:

- **No commercial dual-licensing:** All first-party source code is available exclusively under `AGPL-3.0-or-later`.
- **No proprietary or closed-source components:** Every bundled dependency, OCR model (`Apache-2.0`), and font (`SIL OFL 1.1`) uses a documented open-source license listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **No malware, adware, or potentially unwanted programs (PUPs):** The project contains zero advertisements, zero bundled third-party offers, and zero hidden background services.

---

## 2. Privacy Policy & 100% Read-Only Guarantee

PEP HUD is a pure-native Windows overlay and session tracker for *Petit Planet* engineered with a strict **100% read-only**, local-first privacy architecture (see [SECURITY.md](SECURITY.md) for full details):

- **No memory access:** Never calls `ReadProcessMemory`/`WriteProcessMemory` and never reads or writes game process memory.
- **No process modification:** Never injects DLLs, hooks APIs, intercepts network packets, or modifies game files or assets.
- **No gameplay automation:** Never sends synthetic mouse or keyboard input (`SendInput`).
- **Read-only observation:** Only observes visible game frames via Windows Graphics Capture (WGC) and performs offline OCR locally on the user's CPU.
- **Zero telemetry & strictly local-first storage:** Collects zero background analytics, usage metrics, or personal identifiers. All user settings, profiles, orders, and session history remain stored locally in `./data/` beside `PEP-HUD.exe`.
- **Transparent, user-consented outbound network activity only:**
  1. Optional read-only HTTPS update checks against official GitHub Releases (`github.com/LongLeo287/PEP-HUD`) with mandatory `SHA256SUMS.txt` verification.
  2. Explicit user-initiated, privacy-redacted 1-click bug reporting (`https://pep-hud.vercel.app/api/report` or GitHub Issues) with a full preview and dual-layer client + server redaction that strips UIDs, player names, local paths, and tokens — and never transmits game frames, screenshots, or SQLite databases.

---

## 3. Scope of Code Signing

Automated Authenticode code signing via SignPath.io is auto-gated (`SIGNPATH_ENABLED == 'true'`) and planned for official releases starting from **`v1.1.0`** onwards upon SignPath Foundation approval. Earlier **`v1.0.x`** releases remain unsigned and are distributed with verifiable `SHA256SUMS.txt` checksums and GitHub Build Provenance Attestations.

### Signed Binaries (First-Party Only)
In accordance with SignPath Foundation's *"Sign Your Own Binaries Only"* policy (`packaging/signpath-artifact-config.xml`):

- **Signed:** Only the two first-party Windows x64 executables compiled directly from this repository's source code:
  - `PEP-HUD.exe` inside the **Standard (Latin) Portable** edition (`PEP-HUD-v*-win64-latin-portable.zip`)
  - `PEP-HUD.exe` inside the **Extended (CJK & Non-Latin) Portable** edition (`PEP-HUD-v*-win64-cjk-portable.zip`)
- **Not Re-Signed:** Third-party runtime DLLs, Python standard/extension libraries, ONNX Runtime binaries, PP-OCRv5 models, icons, and open-source fonts are **never** re-signed by PEP HUD.

### Trusted Build Origin
- Signing requests are accepted **exclusively** from automated, reproducible builds executed on public GitHub Actions `windows-latest` runners via [`.github/workflows/release.yml`](.github/workflows/release.yml) for official release tags (`v*.*.*`) on `https://github.com/LongLeo287/PEP-HUD`.
- Build logs, source commits, and GitHub Build Provenance Attestations are publicly auditable on GitHub, and build provenance is verified by SignPath's GitHub Actions Connector.
- Binaries built locally on personal developer workstations are **never** submitted for code signing.

---

## 4. Team Roles & Access Controls

| Role | GitHub Account | Responsibilities |
| --- | --- | --- |
| **Committer** | [`LongLeo287`](https://github.com/LongLeo287) | Maintains source code, packaging scripts, and release tags |
| **Reviewer** | [`LongLeo287`](https://github.com/LongLeo287) | Audits release diffs, privacy checks, and CI build outputs |
| **Approver** | [`LongLeo287`](https://github.com/LongLeo287) | Manually reviews and approves SignPath release signing requests |

### Security Controls
- **Mandatory MFA / 2FA:** Multi-factor authentication is strictly enabled and required on both GitHub and SignPath accounts for all project maintainers.
- **Manual Approval Gate:** The SignPath `release-signing` policy requires explicit manual review and approval by an Approver before the SignPath HSM issues any signature.
- **Secret Isolation:** SignPath API credentials (`SIGNPATH_API_TOKEN`, `SIGNPATH_ORGANIZATION_ID`) are stored solely as encrypted GitHub Actions secrets scoped to the official repository, are never committed to Git, and are never exposed to fork pull requests.
- **Post-Signing Verification:** Before publishing to GitHub Releases, the CI workflow validates every returned executable with PowerShell `Get-AuthenticodeSignature` (`Status -eq 'Valid'`), repackages the final Portable ZIP archives, regenerates `SHA256SUMS.txt` from the signed archives, runs `tools/privacy_audit.py` (`PRIVACY_LEAKS=0`) on the final ZIPs, executes the full automated smoke test (`tools/smoke_portable.py`), and publishes GitHub Build Provenance Attestations.

---

## 5. Reproducible Build & Release Verification

Every official release built by [`.github/workflows/release.yml`](.github/workflows/release.yml) can be independently verified by users before running `PEP-HUD.exe`:

```powershell
# 1. Verify ZIP archive integrity against SHA256SUMS.txt
Get-FileHash .\PEP-HUD-v1.0.3-win64-latin-portable.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt

# 2. Verify GitHub Artifact Build Provenance Attestation (proves the ZIP was
#    built verbatim from LongLeo287/PEP-HUD on public GitHub Actions)
gh attestation verify .\PEP-HUD-v1.0.3-win64-latin-portable.zip --repo LongLeo287/PEP-HUD

# 3. Verify Authenticode signature on extracted PEP-HUD.exe (v1.1.0+ once SignPath is active)
Get-AuthenticodeSignature .\PEP-HUD.exe | Format-List Status, SignerCertificate, TimeStamperCertificate
```

- `gh attestation verify` cryptographically validates the Sigstore/GitHub SLSA build provenance bundle linking the exact archive digest to its source commit and public workflow run.
- Once SignPath Foundation signing is active (`v1.1.0+`), an authentic signed `PEP-HUD.exe` reports `Status : Valid` with a certificate issued to **SignPath Foundation** and a valid cryptographic timestamp.

---

## 6. Security Reporting & Certificate Revocation

See [SECURITY.md](SECURITY.md) for our complete security policy. If you discover a security vulnerability, a tampered binary, suspicious signing activity, or a potential compromise of repository or signing credentials:

1. **Private Security Report (Preferred):** Open a private report via [GitHub Security Advisories](https://github.com/LongLeo287/PEP-HUD/security/advisories/new).
2. **Public Issue Tracking:** For non-sensitive verification questions or policy inquiries, open a [GitHub Issue](https://github.com/LongLeo287/PEP-HUD/issues).

### Incident Response & Revocation Commitment
Upon receiving a credible report of unauthorized signing, malware introduction, or credential compromise, the maintainer will:

- Immediately revoke affected GitHub tokens and SignPath API credentials.
- Remove or quarantine affected release assets from GitHub Releases.
- Promptly notify **SignPath Foundation** to suspend the signing subscription and revoke any affected certificates (including retroactive revocation where warranted).
- Publish a transparent security advisory detailing the impact and remediation steps.
