"""Where the virtual stage keeps its inputs and outputs."""
from __future__ import annotations

from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE.parents[2]
APP_ROOT = REPO_ROOT / "Production_Hub_App"
WEB_DIR = PACKAGE / "web"
SCENES_DIR = PACKAGE / "scenes"

# Generated material is git-ignored (testing/benchmarks/outputs/*): cut-outs
# are congregants, runs are large.
OUTPUT_ROOT = REPO_ROOT / "testing" / "benchmarks" / "outputs" / "virtual_stage"
PEOPLE_DIR = OUTPUT_ROOT / "people"
RUNS_DIR = OUTPUT_ROOT / "runs"
VIRTUAL_HOME = OUTPUT_ROOT / "home"
SUNDAY_PATHS = REPO_ROOT / "testing" / "benchmarks" / "outputs" / "sunday_paths"

LIVE_HOME = Path.home() / "Library" / "Application Support" / "Production Hub"
RECORDINGS_ROOT = LIVE_HOME / "recordings"
