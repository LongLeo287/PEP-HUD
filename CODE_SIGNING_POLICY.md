# Code Signing Policy — PEP HUD

Free code signing provided by SignPath.io, certificate by SignPath Foundation.

---

## 1. Project Overview & Open-Source Commitment

- **Project Name:** PEP HUD
- **Official Repository:** <https://github.com/LongLeo287/PEP-HUD>
- **Official Website:** <https://pep-hud.vercel.app>
- **Official Releases:** <https://github.com/LongLeo287/PEP-HUD/releases>
- **License:** [GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)](LICENSE)

PEP HUD is a free, non-commercial, community-maintained, open-source project licensed strictly under the OSI-approved `AGPL-3.0-or-later` license:

- **No commercial dual-licensing:** All first-party source code is available exclusively under `AGPL-3.0-or-later`.
- **No proprietary or closed-source components:** Every bundled dependency, OCR model (`Apache-2.0`), and font (`SIL OFL 1.1`) uses a documented open-source license listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **No malware, adware, or potentially unwanted programs (PUPs):** The project contains zero advertisements, zero bundled third-party offers, and zero hidden background services.

---

## 2. 100% Read-Only & Privacy Guarantee

PEP HUD is a pure-native Windows overlay and session tracker for *Petit Planet* engineered with a strict **100% read-only** architecture:

- **No memory access:** Never reads or writes game process memory.
- **No process modification:** Never injects DLLs, hooks APIs, or modifies game files or assets.
- **No gameplay automation:** Never sends synthetic mouse or keyboard input.
- **Read-only observation:** Only observes visible game frames via Windows Graphics Capture (WGC) and performs offline OCR locally on the user's CPU.
- **Zero telemetry:** Collects no analytics, usage metrics, or personal identifiers. All user settings and session history remain stored locally in `./data/` beside `PEP-HUD.exe`. The only outbound network activity is an explicit, read-only HTTPS check against official GitHub Releases (`github.com/LongLeo287/PEP-HUD`) for optional version updates and `SHA256SUMS.txt` verification.

---

## 3. Scope of Code Signing

Automated Authenticode code signing via SignPath.io is enabled for official releases starting from **`v1.1.0`** onwards. Earlier **`v1.0.x`** releases remain unsigned and are distributed with verifiable `SHA256SUMS.txt` checksums.

### Signed Binaries (First-Party Only)
In accordance with SignPath Foundation's *"Sign Your Own Binaries Only"* policy:

- **Signed:** Only the two first-party Windows x64 executables compiled directly from this repository's source code:
  - `PEP-HUD.exe` inside the **Standard (Latin) Portable** edition (`PEP-HUD-v*-win64-latin-portable.zip`)
  - `PEP-HUD.exe` inside the **Extended (CJK & Non-Latin) Portable** edition (`PEP-HUD-v*-win64-cjk-portable.zip`)
- **Not Re-Signed:** Third-party runtime DLLs, Python standard/extension libraries, ONNX Runtime binaries, PP-OCRv5 models, icons, and open-source fonts are **never** re-signed by PEP HUD.

### Trusted Build Origin
- Signing requests are accepted **exclusively** from automated builds executed on public GitHub Actions `windows-latest` runners via [`.github/workflows/release.yml`](.github/workflows/release.yml) for official release tags (`v*`) on `https://github.com/LongLeo287/PEP-HUD`.
- Build logs and source commits are publicly auditable on GitHub, and build provenance is verified by SignPath's GitHub Actions Connector.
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
- **Secret Isolation:** SignPath API credentials are stored solely as encrypted GitHub Actions secrets scoped to the official repository, are never committed to Git, and are never exposed to fork pull requests.
- **Post-Signing Verification:** Before publishing to GitHub Releases, the CI workflow validates every returned executable with PowerShell `Get-AuthenticodeSignature` (`Status -eq 'Valid'`), repackages the final Portable ZIP archives, regenerates `SHA256SUMS.txt` from the signed archives, and executes the full automated smoke test (`tools/smoke_portable.py`).

---

## 5. Verifying Official Releases

Users can verify downloaded PEP HUD release archives (`v1.1.0+`) using PowerShell:

```powershell
# 1. Verify ZIP archive integrity against SHA256SUMS.txt
Get-FileHash .\PEP-HUD-v1.1.0-win64-latin-portable.zip -Algorithm SHA256

# 2. Verify Authenticode signature on the extracted PEP-HUD.exe
Get-AuthenticodeSignature .\PEP-HUD.exe | Format-List Status, SignerCertificate, TimeStamperCertificate
```

An authentic signed binary (`v1.1.0+`) reports `Status : Valid` with a certificate issued to **SignPath Foundation** and a valid cryptographic timestamp.

---

## 6. Security Reporting & Certificate Revocation

If you discover a security vulnerability, a tampered binary, suspicious signing activity, or a potential compromise of repository or signing credentials:

1. **Private Security Report (Preferred):** Open a private report via [GitHub Security Advisories](https://github.com/LongLeo287/PEP-HUD/security/advisories/new).
2. **Public Issue Tracking:** For non-sensitive verification questions or policy inquiries, open a [GitHub Issue](https://github.com/LongLeo287/PEP-HUD/issues).

### Incident Response & Revocation Commitment
Upon receiving a credible report of unauthorized signing, malware introduction, or credential compromise, the maintainer will:

- Immediately revoke affected GitHub tokens and SignPath API credentials.
- Remove or quarantine affected release assets from GitHub Releases.
- Promptly notify **SignPath Foundation** to suspend the signing subscription and revoke any affected certificates (including retroactive revocation where warranted).
- Publish a transparent security advisory detailing the impact and remediation steps.
