"""Build a relocatable skill archive and verify the digest of every stored file."""
import argparse
import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = "pcb-design-workbench"
VERSION = "1.2.0"
MANIFEST = "package-manifest.json"
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"}
SKIP_FILES = {".DS_Store", "Thumbs.db", ".env", ".gitattributes"}


def payload():
    files = []
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(names):
            path = Path(base, name)
            if path == ROOT / MANIFEST or name in SKIP_FILES or path.suffix in {".pyc", ".pyo"}:
                continue
            if path.is_symlink():
                raise ValueError(f"Unexpected symbolic link: {path}")
            data = path.read_bytes()
            files.append({"path": path.relative_to(ROOT).as_posix(), "bytes": len(data),
                          "sha256": hashlib.sha256(data).hexdigest()})
    return sorted(files, key=lambda item: item["path"])


def build(output):
    if output.is_relative_to(ROOT):
        raise ValueError("Choose an output outside the installed skill.")
    files = payload()
    manifest = {"name": SKILL, "version": VERSION, "algorithm": "SHA-256", "files": files}
    manifest_data = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as handle:
        temp = Path(handle.name)
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for file in files:
                archive.write(ROOT / file["path"], f"{SKILL}/{file['path']}")
            archive.writestr(f"{SKILL}/{MANIFEST}", manifest_data)
        with zipfile.ZipFile(temp) as archive:
            if archive.testzip() or len(archive.namelist()) != len(files) + 1:
                raise ValueError("Archive member verification failed.")
            for file in files:
                data = archive.read(f"{SKILL}/{file['path']}")
                if hashlib.sha256(data).hexdigest() != file["sha256"]:
                    raise ValueError(f"Changed while packing: {file['path']}")
        os.replace(temp, output)
        (ROOT / MANIFEST).write_bytes(manifest_data)
    finally:
        temp.unlink(missing_ok=True)
    print(f"{len(files)} payload files; SHA256 {hashlib.sha256(output.read_bytes()).hexdigest()}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Destination ZIP")
    build(parser.parse_args().output.resolve())
