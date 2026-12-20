# Security Policy

## Supported Versions
Security patches apply to the latest `0.2.x` release line.

## Reporting a Vulnerability
If you discover a security vulnerability in SonicShield Lab (for example: buffer/allocation DoS in WAV/frame parsing, terminal/UI injection bypass, SSRF/path traversal in `airgap monitor` or `airgap web`, or dependency risks):

1. **Do NOT open a public GitHub issue** with exploit payloads before coordinated triage.
2. Collect affected versions without sensitive keys using:
   ```bash
   airgap doctor --out sanitized_report.zip
   ```
3. Email the maintainer team via the private security contact listed on the repository/distribution portal with steps to reproduce, version info, and potential impact.
4. Expect acknowledgment within **72 hours** and coordinated disclosure remediation prior to public advisory publication.

## Defensive Design Guarantees
- Local-only web server binds strictly to `127.0.0.1` by default with bundled static assets (zero CDNs, CSP `script-src 'self'`).
- Webhook delivery is disabled by default and restricted to loopback unless explicitly overridden (`--allow-remote-webhook`).
- Core runtime requires only `numpy` and Python standard library (`>= 3.10`).
- Continuous fuzz testing, Semgrep checks, AST security invariants, and STRIDE threat model documentation (`docs/THREAT_MODEL.md`, `docs/SECURITY_REVIEW.md`) ship directly in the repository.
