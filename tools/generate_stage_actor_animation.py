#!/usr/bin/env -S uv run python
"""Compatibility import for the stage builder's portable actor animation."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stage-editor"))
from stage_actor_animation import append_actor_animation  # noqa: E402,F401
