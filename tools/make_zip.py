"""Create dist/tcp-game-source.zip for Blackboard (source code + run instructions).

    python tools/make_zip.py
"""

from __future__ import annotations

import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INCLUDE = ["tcpgame", "tests", "cases", "tools", "README.md", "requirements.txt", "requirements-dev.txt"]
SKIP_DIRS = {"__pycache__", ".pytest_cache"}


def main() -> None:
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    out = os.path.join(ROOT, "dist", "tcp-game-source.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in INCLUDE:
            path = os.path.join(ROOT, item)
            if os.path.isfile(path):
                zf.write(path, os.path.join("tcp-game", item))
                continue
            for folder, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                for name in sorted(files):
                    if name.endswith(".pyc"):
                        continue
                    full = os.path.join(folder, name)
                    zf.write(full, os.path.join("tcp-game", os.path.relpath(full, ROOT)))
    print(out)


if __name__ == "__main__":
    main()
