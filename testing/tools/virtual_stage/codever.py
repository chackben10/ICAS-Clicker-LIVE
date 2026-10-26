"""Run the virtual stage against any committed version of the tracking.

  PYTHONPATH=$(python3 -m testing.tools.virtual_stage.codever 749e7b1):. python3 -m testing.tools.virtual_stage.fast ...

``export(ref)`` writes that commit's Production_Hub_App (git archive, no
worktree) under testing/benchmarks/outputs/virtual_stage/code/<sha>/ once and
returns the folder to put first on PYTHONPATH. ``describe()`` says which code
a run used: an exported commit, or this checkout's HEAD (+ uncommitted).
"""
from __future__ import annotations

import subprocess
import sys
import tarfile
import io
from pathlib import Path

from testing.tools.virtual_stage.paths import OUTPUT_ROOT, REPO_ROOT

CODE_DIR = OUTPUT_ROOT / "code"


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()


def export(ref: str) -> Path:
    sha = _git("rev-parse", "--short=7", ref)
    folder = CODE_DIR / sha
    app = folder / "Production_Hub_App"
    if not (app / "production_hub").is_dir():
        data = subprocess.run(["git", "-C", str(REPO_ROOT), "archive", sha, "Production_Hub_App/production_hub"],
                              capture_output=True, check=True).stdout
        folder.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            archive.extractall(folder, filter="data")
    return app


def describe(module_file: str) -> str:
    path = Path(module_file).resolve()
    try:
        relative = path.relative_to(CODE_DIR.resolve())
        return f"{relative.parts[0]} (exported commit)"
    except ValueError:
        head = _git("rev-parse", "--short=7", "HEAD")
        dirty = _git("status", "--porcelain", "--", "Production_Hub_App/production_hub")
        return f"{head}{' + uncommitted changes' if dirty else ''} (working tree)"


if __name__ == "__main__":
    print(export(sys.argv[1]))
