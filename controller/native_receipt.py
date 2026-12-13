"""Verify native producer conversion receipts before any destination operation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import uuid


def verify_native_receipt(metadata_path, receipt_path, state, disk_index):
    if not receipt_path:
        raise ValueError("Native apply requires a reference conversion receipt")
    data = Path(metadata_path).read_bytes()
    metadata = json.loads(data.decode("utf-8-sig"))
    receipt = json.loads(Path(receipt_path).read_text(encoding="utf-8-sig"))
    capture = metadata.get("frozen_capture") or {}
    if not isinstance(capture, dict) or not isinstance(receipt, dict):
        raise ValueError("Invalid native receipt structure")
    digest = capture.get("full_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Native capture has no valid full-disk digest")
    if receipt.get("verified") is not True or receipt.get("consistency_level") != 2:
        raise ValueError("Native reference conversion was not verified as crash-consistent")
    if receipt.get("metadata_sha256") != hashlib.sha256(data).hexdigest():
        raise ValueError("Native metadata does not match its conversion receipt")
    if receipt.get("full_sha256") != digest or capture.get("virtual_size") != metadata.get("virtual_size"):
        raise ValueError("Native digest/size attestation does not match")
    if (not metadata.get("reference_to") or not capture.get("target_rct_id") or
            receipt.get("instance_id") != metadata.get("reference_to") or
            capture.get("recovery_snapshot_instance_id") != metadata.get("reference_to") or
            receipt.get("target_rct_id") != capture.get("target_rct_id")):
        raise ValueError("Native checkpoint/RCT identity does not match conversion")
    source_id = uuid.UUID(state.source["vm_id"])
    if uuid.UUID(receipt["vm_id"]) != source_id or uuid.UUID(capture["vm_id"]) != source_id:
        raise ValueError("Native receipt belongs to another source VM")
    identifiers = state.baseline.get("reference_point", {}).get("VirtualDiskIdentifiers", [])
    if not isinstance(identifiers, list) or disk_index < 0 or disk_index >= len(identifiers) or receipt.get("virtual_disk_identifier") != identifiers[disk_index]:
        raise ValueError("Native receipt belongs to another source disk")
    return {"full_sha256": digest, "metadata_sha256": receipt["metadata_sha256"]}
