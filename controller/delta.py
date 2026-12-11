from __future__ import annotations

import array
import fcntl
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable

CHUNK_SIZE = 4 * 1024 * 1024


@dataclass(frozen=True)
class ChangedRange:
    offset: int
    length: int

    def validate(self) -> None:
        if self.offset < 0:
            raise ValueError("range offset cannot be negative")
        if self.length <= 0:
            raise ValueError("range length must be positive")


def validate_ranges(ranges: Iterable[ChangedRange], virtual_size: int | None = None) -> list[ChangedRange]:
    ordered = sorted(ranges, key=lambda r: r.offset)
    previous_end = 0
    for i, item in enumerate(ordered):
        item.validate()
        if i and item.offset < previous_end:
            raise ValueError("changed ranges overlap")
        end = item.offset + item.length
        if virtual_size is not None and end > virtual_size:
            raise ValueError("changed range extends beyond virtual disk size")
        previous_end = end
    return ordered


def apply_delta_bundle(
    metadata_path: str | Path,
    payload_path: str | Path,
    target_path: str | Path,
    *,
    fsync: bool = True,
) -> dict:
    """Validate an immutable bundle completely, then update a stopped raw disk.

    The caller owns VM shutdown, migration/disk identity and exclusive access to
    the target. Both payload and target stay open throughout the operation. All
    metadata, payload bounds and hashes are checked before the first write.
    Success requires complete writes and destination readback; by default it
    also requires fsync. An I/O failure during application is not transactional:
    retain the previous reference point and replay the same complete bundle.
    """
    metadata_file = Path(metadata_path)
    payload_file = Path(payload_path)
    target = Path(target_path)
    meta = json.loads(metadata_file.read_text(encoding="utf-8"))

    if type(meta.get("format_version")) is not int or meta["format_version"] != 1:
        raise ValueError("unsupported delta bundle format")

    virtual_size = _integer(meta, "virtual_size", minimum=1)
    payload_size = _integer(meta, "payload_size")
    expected_payload_hash = _digest(meta, "payload_sha256")
    entries = sorted(meta["ranges"], key=lambda x: _integer(x, "offset"))
    ranges = validate_ranges(
        [ChangedRange(_integer(x, "offset"), _integer(x, "length", minimum=1)) for x in entries],
        virtual_size,
    )
    payload_spans = []
    for entry in entries:
        start = _integer(entry, "payload_offset")
        end = start + entry["length"]
        if end > payload_size:
            raise ValueError("changed range exceeds payload size")
        _digest(entry, "sha256")
        payload_spans.append((start, end))
    cursor = 0
    for start, end in sorted(payload_spans):
        if start != cursor:
            raise ValueError("payload ranges must cover the payload without gaps or overlaps")
        cursor = end
    if cursor != payload_size:
        raise ValueError("payload size does not match changed ranges")

    total_written = 0
    with payload_file.open("rb") as payload:
        if os.fstat(payload.fileno()).st_size != payload_size:
            raise ValueError("delta payload size mismatch")
        if _hash_stream(payload, 0, payload_size) != expected_payload_hash:
            raise ValueError("delta payload SHA-256 mismatch")
        for entry in entries:
            if _hash_stream(payload, entry["payload_offset"], entry["length"]) != _digest(entry, "sha256"):
                raise ValueError(f"range checksum mismatch at offset {entry['offset']}")

        fd = os.open(target, os.O_RDWR)
        try:
            target_stat = os.fstat(fd)
            payload_stat = os.fstat(payload.fileno())
            if (target_stat.st_dev, target_stat.st_ino) == (payload_stat.st_dev, payload_stat.st_ino):
                raise ValueError("target must not be the delta payload")
            if _target_size(fd) < virtual_size:
                raise ValueError("target is smaller than virtual disk size")
            for item, entry in zip(ranges, entries, strict=True):
                payload.seek(entry["payload_offset"])
                remaining = item.length
                dest = item.offset
                while remaining:
                    block = payload.read(min(CHUNK_SIZE, remaining))
                    if not block:
                        raise ValueError("delta payload ended before range data completed")
                    view = memoryview(block)
                    while view:
                        count = os.pwrite(fd, view, dest)
                        if count <= 0:
                            raise OSError("delta write made no progress")
                        view = view[count:]
                        dest += count
                        total_written += count
                    remaining -= len(block)
            if fsync:
                os.fsync(fd)
            for entry in entries:
                h = hashlib.sha256()
                remaining = entry["length"]
                offset = entry["offset"]
                while remaining:
                    block = os.pread(fd, min(CHUNK_SIZE, remaining), offset)
                    if not block:
                        raise OSError("destination readback ended early")
                    h.update(block)
                    offset += len(block)
                    remaining -= len(block)
                if h.hexdigest() != _digest(entry, "sha256"):
                    raise OSError(f"destination readback checksum mismatch at {entry['offset']}")
        finally:
            os.close(fd)

    return {
        "target": str(target),
        "ranges": len(ranges),
        "bytes_written": total_written,
        "sequence": meta.get("sequence"),
        "reference_from": meta.get("reference_from"),
        "reference_to": meta.get("reference_to"),
        "destination_verified": True,
    }


def _integer(entry: dict, key: str, *, minimum: int = 0) -> int:
    value = entry.get(key)
    if type(value) is not int or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    return value


def _digest(entry: dict, key: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value):
        raise ValueError(f"{key} must be a SHA-256 hex digest")
    return value.lower()


def _hash_stream(handle: BinaryIO, offset: int, length: int) -> str:
    handle.seek(offset)
    h = hashlib.sha256()
    while length:
        block = handle.read(min(CHUNK_SIZE, length))
        if not block:
            raise ValueError("delta payload ended before range data completed")
        h.update(block)
        length -= len(block)
    return h.hexdigest()


def _target_size(fd: int) -> int:
    """Read Linux raw-device capacity without changing its seek position."""
    info = os.fstat(fd)
    if stat.S_ISREG(info.st_mode):
        return info.st_size
    if stat.S_ISBLK(info.st_mode):
        capacity = array.array("Q", [0])
        fcntl.ioctl(fd, 0x80081272, capacity, True)  # Linux BLKGETSIZE64
        return capacity[0]
    raise ValueError("target must be a regular raw file or block device")


def build_bundle_from_raw(
    source: BinaryIO,
    ranges: Iterable[ChangedRange],
    payload_path: str | Path,
    metadata_path: str | Path,
    *,
    migration_id: str,
    disk_id: str,
    virtual_size: int,
    sequence: int,
    reference_from: str,
    reference_to: str,
) -> dict:
    ordered = validate_ranges(ranges, virtual_size)
    payload_file = Path(payload_path)
    payload_file.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    payload_offset = 0
    payload_hash = hashlib.sha256()

    with payload_file.open("wb") as out:
        for item in ordered:
            source.seek(item.offset)
            remaining = item.length
            range_hash = hashlib.sha256()
            start = payload_offset
            while remaining:
                data = source.read(min(CHUNK_SIZE, remaining))
                if not data:
                    raise ValueError("source ended before requested changed range")
                out.write(data)
                range_hash.update(data)
                payload_hash.update(data)
                remaining -= len(data)
                payload_offset += len(data)
            entries.append(
                {
                    "offset": item.offset,
                    "length": item.length,
                    "payload_offset": start,
                    "sha256": range_hash.hexdigest(),
                }
            )

    meta = {
        "format_version": 1,
        "migration_id": migration_id,
        "disk_id": disk_id,
        "virtual_size": virtual_size,
        "sequence": sequence,
        "reference_from": reference_from,
        "reference_to": reference_to,
        "ranges": entries,
        "payload_size": payload_offset,
        "payload_sha256": payload_hash.hexdigest(),
    }
    Path(metadata_path).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta
