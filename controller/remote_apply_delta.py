#!/usr/bin/env python3
"""Remote CLI for the shared writer; deploy delta.py beside this script.

ProxmoxSSH owns transfer, stopped-VM checks and RBD mapping. This entry point
reports success only after the shared writer validates, flushes and reads back
all changed ranges. An error exits nonzero so the reference cannot advance.
"""
from __future__ import annotations

import argparse
import json
import sys

from delta import apply_delta_bundle


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--metadata", required=True)
    ap.add_argument("--payload", required=True)
    ap.add_argument("--target", required=True)
    args = ap.parse_args()
    try:
        result = apply_delta_bundle(args.metadata, args.payload, args.target)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
