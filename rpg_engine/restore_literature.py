"""Offline bootstrap for the verified private Linux bundle. No campaign access.

Run from the root of the extracted bundle: python3 restore_literature.py ZIP_DIR
The system Python running pip may differ from the target CPython 3.13.
"""
from pathlib import Path
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
MODEL = "npr-public-e5-model.zip"
RUNTIME = "npr-public-e5-linux-py313(1).zip"
ZIP_HASH = {
    MODEL: "40809b28c83ae6a6b193b0ba8e2efd890f7336c345eb8fbc406a330376ca9abc",
    RUNTIME: "8e027e2ea7ac53bdb2b07b2bc86e042d7862baef1a8bc0f9c869da9b22919352",
}
WEIGHTS = {"model.onnx": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
           "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"}


def check(path, expected):
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for part in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(part)
    if sha.hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {path.name}")


def install(folder, python):
    subprocess.run([python, "-I", "-c", "import sys, platform, sqlite3; "
                    "assert sys.version_info[:2]==(3,13) and sys.platform=='linux' "
                    "and platform.machine()=='x86_64'; "
                    "sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)')"],
                   check=True)
    for name, digest in ZIP_HASH.items():
        check(folder/name, digest)
    destination = ROOT / ".e5"
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp)
            with zipfile.ZipFile(folder/MODEL) as z:
                z.extractall(path/"cache"/"model")
            with zipfile.ZipFile(folder/RUNTIME) as z:
                z.extractall(path)
            # The whole wheelhouse belongs to a single, hash-checked platform
            # bundle. Do not mix it with the host's Python site packages.
            wheels = sorted(map(str, (path/"wheelhouse").glob("*.whl")))
            subprocess.run([sys.executable, "-m", "pip", "--isolated", "--python", python,
                            "install", "--no-index", "--ignore-installed", "--no-compile",
                            "--disable-pip-version-check", "--no-deps",
                            "--target", str(path/"cache"/"deps"), "-q", *wheels], check=True)
            (path/"cache").rename(destination)
    for name, digest in WEIGHTS.items():
        check(destination/"model"/name, digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--python", default="python3.13")
    args = parser.parse_args()
    if not (ROOT/"library.sqlite").is_file():
        parser.error("Use the script at the root of the private ZIP")
    for name, digest in json.loads((ROOT/"manifest.json").read_text(encoding="utf-8")).items():
        if name != "library.sqlite":  # Live local pins and incremental updates change the DB.
            check(ROOT/name, digest)
    args.python = shutil.which(args.python)
    if not args.python:
        parser.error("CPython 3.13 not found")
    install(args.folder, args.python)
    def run(*cmd):
        return json.loads(subprocess.check_output([args.python, "-I", str(ROOT/"reader.py"), *cmd]))
    result = run("verify")
    expected = json.loads((ROOT/"verified.json").read_text(encoding="utf-8"))
    if expected["sha256"] != result["sha256"]:
        raise ValueError("This database differs from the release. Verify your working copy separately.")
    nav = run("explore", "близость при несовместимых убеждениях")
    if nav["mode"] != "hybrid" or not nav["paths"] or nav["neighbors"] != "available":
        raise RuntimeError("incomplete hybrid search")
    sample = run("read", next(iter(nav["examples"].values()))["id"], "--context", "200")
    if not sample["text"].strip():
        raise ValueError("no original")
    print(json.dumps({"verified": result["verified"], "mode": nav["mode"],
                      "example": sample["id"], "read_characters": len(sample["text"])},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
