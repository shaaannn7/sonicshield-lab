#!/usr/bin/env python3
"""Generate a deterministic CycloneDX 1.5 JSON SBOM (`sbom.cdx.json`) offline."""

from __future__ import annotations

import hashlib
import importlib.metadata as md
import json
import uuid
from pathlib import Path
from typing import Any


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _py_component(
    name: str,
    *,
    scope: str,
    default_version: str,
    license_id: str,
    group_note: str,
) -> dict[str, Any]:
    try:
        meta = md.metadata(name)
        version = str(meta["Version"])
    except md.PackageNotFoundError:
        version = default_version

    return {
        "type": "library",
        "bom-ref": f"pkg:pypi/{name}@{version}",
        "name": name,
        "version": version,
        "scope": scope,
        "purl": f"pkg:pypi/{name}@{version}",
        "licenses": [{"license": {"id": license_id}}],
        "properties": [{"name": "sonicshield:extra", "value": group_note}],
    }


def build_sbom(root: Path) -> dict[str, Any]:
    sys_path_version = "0.3.0"
    init_py = root / "src" / "sonicshield_lab" / "__init__.py"
    for line in init_py.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            sys_path_version = line.split("=", 1)[1].strip().strip("\"'")
            break

    react_js = root / "src" / "sonicshield_lab" / "web" / "static" / "react.production.min.js"
    react_dom_js = root / "src" / "sonicshield_lab" / "web" / "static" / "react-dom.production.min.js"

    components: list[dict[str, Any]] = [
        _py_component("numpy", scope="required", default_version=">=1.24,<3.0", license_id="BSD-3-Clause", group_note="core"),
        _py_component("tomli", scope="optional", default_version=">=2.0,<3.0", license_id="MIT", group_note="python<3.11"),
        _py_component("sounddevice", scope="optional", default_version=">=0.4.6,<1.0", license_id="MIT", group_note="[audio]"),
        _py_component("fastapi", scope="optional", default_version=">=0.110,<1.0", license_id="MIT", group_note="[web]"),
        _py_component("uvicorn", scope="optional", default_version=">=0.27,<1.0", license_id="BSD-3-Clause", group_note="[web]"),
        _py_component("starlette", scope="optional", default_version=">=0.36", license_id="BSD-3-Clause", group_note="[web-transitive]"),
        _py_component("pydantic", scope="optional", default_version=">=2.0,<3.0", license_id="MIT", group_note="[web-transitive]"),
        _py_component("python-multipart", scope="optional", default_version=">=0.0.9,<1.0", license_id="Apache-2.0", group_note="[web]"),
        _py_component("websockets", scope="optional", default_version=">=12.0,<18.0", license_id="BSD-3-Clause", group_note="[web]"),
        _py_component("matplotlib", scope="optional", default_version=">=3.7,<4.0", license_id="PSF-2.0", group_note="[eval]"),
        {
            "type": "library",
            "bom-ref": "pkg:npm/react@18.3.1",
            "name": "react",
            "version": "18.3.1",
            "scope": "optional",
            "purl": "pkg:npm/react@18.3.1",
            "licenses": [{"license": {"id": "MIT"}}],
            "hashes": [{"alg": "SHA-256", "content": _sha256_file(react_js)}],
            "properties": [{"name": "sonicshield:extra", "value": "[web-bundled-static]"}],
        },
        {
            "type": "library",
            "bom-ref": "pkg:npm/react-dom@18.3.1",
            "name": "react-dom",
            "version": "18.3.1",
            "scope": "optional",
            "purl": "pkg:npm/react-dom@18.3.1",
            "licenses": [{"license": {"id": "MIT"}}],
            "hashes": [{"alg": "SHA-256", "content": _sha256_file(react_dom_js)}],
            "properties": [{"name": "sonicshield:extra", "value": "[web-bundled-static]"}],
        },
    ]

    serial_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"https://sonicshield.local/sbom/{sys_path_version}")
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial_uuid}",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "bom-ref": f"pkg:pypi/sonicshield-lab@{sys_path_version}",
                "name": "sonicshield-lab",
                "version": sys_path_version,
                "licenses": [{"license": {"id": "Apache-2.0"}}],
            },
            "tools": [{"vendor": "SonicShield Lab", "name": "scripts/generate_sbom.py", "version": "1.0"}],
        },
        "components": components,
    }


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    out = root / "sbom.cdx.json"
    bom = build_sbom(root)
    out.write_text(json.dumps(bom, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote CycloneDX 1.5 SBOM with {len(bom['components'])} components to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
