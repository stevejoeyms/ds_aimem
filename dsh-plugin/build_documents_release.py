"""Stage the reviewed 0.1.14 baseline plus the current aimem package and document runtime."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile

import re

HERE = Path(__file__).resolve().parent
BASE_SHA = "282c636ef2066ac4882f4788106ee87124560e52f67f7c8cd8e06f424582ca3b"
VERSION = re.search(r'__version__ = "([^"]+)"', (HERE.parent / "src/aimem/__init__.py").read_text(encoding="utf-8"))[1]
MODULES = ("document_panel_worker", "document_local_cli", "document_directory", "document_local_worker", "document_once", "document_recall", "document_xlsx")
WHEEL_TOPS = {"pypdf", "pypdf-6.12.2.dist-info", "docx", "python_docx-1.2.0.dist-info", "lxml", "lxml-6.1.3.dist-info", "openpyxl", "openpyxl-3.1.5.dist-info", "et_xmlfile", "et_xmlfile-2.0.0.dist-info"}


def sha(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", type=Path, required=True)
    ap.add_argument("--wheelhouse", type=Path, required=True, help="Pre-downloaded hash-locked PyPI wheels")
    args = ap.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        ap.error("Requires Windows x64 CPython 3.12")
    base = HERE.parent / "dist/aimem-memory-0.1.14-win-x64.tgz"
    if sha(base) != BASE_SHA:
        ap.error("Baseline differs from the verified 0.1.14 build record")
    stage = args.stage.resolve()
    stage.mkdir()  # Refuse existing paths; do not mingle with another build.
    with tarfile.open(base) as archive:
        members = archive.getmembers()
        for m in members:
            path = PurePosixPath(m.name)
            if not m.isfile() or path.parts[0] != "package" or len(path.parts) < 2 or ".." in path.parts or any(c in m.name for c in ("\\", ":")):
                raise ValueError(f"Unexpected baseline member: {m.name}")
        archive.extractall(stage, filter="data")
    pkg = stage / "package"
    (pkg / "vendor/pywin32.pth").unlink()  # Runtime already uses explicit import paths (-I -S).
    lock = HERE / "documents-win-amd64-py312.lock"
    wheels = stage / "verified-document-libs"
    subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "install", "--no-index", "--find-links", str(args.wheelhouse.resolve()), "--no-compile", "--no-deps", "--only-binary=:all:", "--require-hashes", "--target", str(wheels), "-r", str(lock)], check=True)
    if {p.name for p in wheels.iterdir()} != WHEEL_TOPS:
        raise ValueError("Unexpected document wheel payload")
    for top in sorted(wheels.iterdir()):
        for path in sorted(p for p in top.rglob("*") if p.is_file()):
            if path.is_symlink() or path.suffix in {".pth", ".pyc", ".pyo"}:
                raise ValueError(f"Unexpected wheel member: {path.name}")
            target = pkg / "vendor" / path.relative_to(wheels)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write(path.read_bytes())
    (pkg / "licenses" / lock.name).write_bytes(lock.read_bytes())
    # Ship this repository's package, not the baseline's stale copies: modules
    # changed after 0.1.14 (kg_extract / preferences / msg_cursor, scheduler,
    # graph, llm, db, config) must travel with the plugin.
    for path in sorted((HERE.parent / "src/aimem").rglob("*.py")):
        rel = path.relative_to(HERE.parent)
        if "tests" in rel.parts or "__pycache__" in rel.parts:
            continue
        target = pkg / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    for name in ("plugin_runtime.py", "README.md", "index.js", "client.cjs", "document-panel-host.js"):
        (pkg / name).write_bytes((HERE / name).read_bytes())
    manifest = json.loads((pkg / "package.json").read_bytes())
    (pkg / "client.document-panel.js").write_bytes((HERE / "document-panel.cjs").read_bytes())
    manifest["version"] = VERSION
    manifest["files"].extend(["document-panel-host.js", "client.document-panel.js"])
    manifest["dsh"]["client"]["inject"].append("@deepseek-ai/dsh-client-connection")
    (pkg / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    init = pkg / "src/aimem/__init__.py"
    lines = init.read_text(encoding="utf-8").splitlines()
    init.write_text("\n".join(f'__version__ = "{VERSION}"' if line.startswith("__version__ =") else line for line in lines) + "\n", encoding="utf-8")
    print(pkg)


if __name__ == "__main__":
    main()
