#!/usr/bin/env python3
"""Export the shared read-only profile catalog for the standalone UI build."""
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "controller"))
from guests import profile_catalog

(root / "ui/src/guest-profiles.json").write_text(json.dumps(profile_catalog(), indent=2) + "\n")
