"""Launch the same NPR CLI in an isolated private bundle, even without the optional runtime."""
import os
from pathlib import Path
import sys


def main():
    root = Path(__file__).resolve().parent
    if not (root/"library.sqlite").is_file():
        raise FileNotFoundError("Run reader.py from the private release")
    sys.path[:0] = [str(root), str(root/".e5"/"deps")]
    os.environ["NPR_MEANING_MODEL"] = str(root/".e5"/"model")
    os.environ.setdefault("NPR_E5_THREADS", "3")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    from rpg_engine import literary_atlas
    sys.argv[1:1] = ["--db", str(root/"library.sqlite")]
    literary_atlas.main()


if __name__ == "__main__":
    main()
