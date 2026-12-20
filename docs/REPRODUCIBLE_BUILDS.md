# Reproducible Builds & SBOM Verification

SonicShield Lab generates deterministic offline distribution artifacts and an accompanying CycloneDX 1.5 Software Bill of Materials (`sbom.cdx.json`).

## Artifacts Built & Verified
1. **Standard Python Wheel & Source Distribution:**
   ```bash
   python3 -m build --wheel --sdist
   ```
   Outputs under `dist/`:
   - `sonicshield_lab-<version>-py3-none-any.whl`
   - `sonicshield_lab-<version>.tar.gz`
2. **Offline Single-File Zipapp (Zero-Installer USB Deployment):**
   ```bash
   python3 scripts/build_zipapp.py
   ```
   Outputs `dist/sonicshield-lab-<version>.pyz` containing pure Python source + bundled static assets (`web/static/*`) executable anywhere with Python >= 3.10 and NumPy.
3. **CycloneDX 1.5 JSON SBOM:**
   ```bash
   python3 scripts/generate_sbom.py
   ```
   Writes `sbom.cdx.json` with SPDX license identifiers and SHA-256 checksums for bundled React/ReactDOM assets.

## Deterministic / Reproducible Build Guidance
For bit-for-bit reproducible archives in release pipelines:
- Export a fixed epoch via `SOURCE_DATE_EPOCH` matching the Git tag commit timestamp:
  ```bash
  export SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
  export PYTHONHASHSEED=0
  python3 -m build --wheel --sdist --no-isolation
  ```
- Inspect static frontend integrity against `sbom.cdx.json`:
  ```bash
  sha256sum src/sonicshield_lab/web/static/react*.min.js
  ```
- Verify wheel contents include all bundled offline assets:
  ```bash
  python3 -m zipfile -l dist/sonicshield_lab-*.whl | grep web/static
  ```
