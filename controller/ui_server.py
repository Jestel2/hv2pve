#!/usr/bin/env python3
"""Serve the portable read-only UI and an explicitly supplied receipt.

This process owns no migration execution authority and never opens a remote
connection. The operator supplies a sanitized UI receipt using --receipt or
HV2PVE_UI_RECEIPT. An absent receipt returns 503; lab data is never substituted.
Bind to loopback by default. Put an authenticated TLS proxy in front before
exposing this preview to other machines.
"""
from __future__ import annotations

import argparse
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from guests import profile_catalog
from workspace import Workspace, Conflict


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, receipt: Path | None, workspace: Workspace | None = None,
                 origins: set[str] | None = None, **kwargs):
        self.receipt = receipt
        self.workspace = workspace
        self.origins = origins or set()
        super().__init__(*args, **kwargs)

    def json_response(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in {"/api/environment", "/api/migrations"}:
            return self.send_error(501)
        if not self.workspace:
            return self.json_response({"error": "Workspace writes are not configured"}, 503)
        # These endpoints create local metadata only. Cross-origin browser writes
        # are rejected; no shell commands or credential parameters are accepted.
        origin = self.headers.get("Origin", "")
        if origin not in self.origins or self.headers.get("Host") != urlsplit(origin).netloc:
            return self.json_response({"error": "Same-origin request required"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 32768 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a bounded JSON request")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object")
            if path == "/api/environment":
                return self.json_response(self.workspace.save_environment(payload))
            return self.json_response(self.workspace.create(payload), 201)
        except Conflict as error:
            self.json_response({"error": str(error)}, 409)
        except (ValueError, TypeError, KeyError) as error:
            self.json_response({"error": str(error)}, 400)
        except OSError:
            self.json_response({"error": "Workspace persistence unavailable"}, 503)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/workspace" or path.startswith("/api/migrations/"):
            if not self.workspace:
                return self.json_response({"error": "Workspace is not configured"}, 503)
            try:
                if path == "/api/workspace":
                    return self.json_response(self.workspace.overview())
                parts = path.strip("/").split("/")
                if len(parts) == 4 and parts[3] == "preflight":
                    return self.json_response(self.workspace.preflight(parts[2]))
                if len(parts) == 3:
                    return self.json_response(self.workspace.public_state(self.workspace.state(parts[2])))
                return self.json_response({"error": "Unknown route"}, 404)
            except FileNotFoundError:
                return self.json_response({"error": "Migration not found"}, 404)
            except (ValueError, TypeError, KeyError):
                return self.json_response({"error": "Invalid workspace data or migration ID"}, 400)
            except OSError:
                return self.json_response({"error": "Workspace unavailable"}, 503)
        if urlsplit(self.path).path == "/api/guest-profiles":
            body = json.dumps(profile_catalog()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if urlsplit(self.path).path != "/api/snapshot":
            return super().do_GET()
        try:
            if self.receipt is None:
                raise ValueError("No receipt configured")
            payload = json.loads(self.receipt.read_text(encoding="utf-8"))
            # A receipt is evidence, never a substitute for MigrationState.
            for key in ("checked_at", "environment", "migration", "validation", "vms"):
                if key not in payload:
                    raise ValueError("Incomplete receipt")
            datetime.fromisoformat(payload["checked_at"])
            for key in ("name", "description"):
                if not isinstance(payload["environment"].get(key), str):
                    raise ValueError("Invalid environment")
            for key in ("name", "guest_os", "source_platform", "source_host",
                        "source_network", "destination_name", "destination_node",
                        "destination_storage", "destination_network"):
                if not isinstance(payload["migration"].get(key), str):
                    raise ValueError("Invalid migration")
            for key in ("vcpus", "memory_gib", "disk_gib", "destination_vmid"):
                if not isinstance(payload["migration"].get(key), (int, float)) or payload["migration"][key] <= 0:
                    raise ValueError("Invalid migration resources")
            validation = payload["validation"]
            if validation.get("mode") != "native-rct":
                raise ValueError("Unsupported capture mode")
            # This initial view supports only the verified rehearsal contract.
            # Reject other states instead of drawing a misleading success view.
            for key in ("all_full_digests_match", "latest_isolated_boot_verified",
                        "exact_replay_verified", "truncated_staging_rejected_before_target_open"):
                if validation.get(key) is not True:
                    raise ValueError("Unverified receipt")
            if validation.get("production_cutover") is not False or validation.get("source_stopped") is not False:
                raise ValueError("Unsupported receipt phase")
            if not validation.get("captures"):
                raise ValueError("Missing captures")
            for capture in validation["captures"]:
                for key in ("ranges", "bytes_written", "payload_sequence"):
                    if not isinstance(capture.get(key), int) or capture[key] < 0:
                        raise ValueError("Invalid capture")
                for key in ("reference_to", "full_sha256"):
                    if not isinstance(capture.get(key), str):
                        raise ValueError("Invalid capture identity")
            if not isinstance(payload["vms"], list):
                raise ValueError("Invalid inventory")
            for vm in payload["vms"]:
                for key in ("name", "node", "status"):
                    if not isinstance(vm.get(key), str):
                        raise ValueError("Invalid inventory identity")
                for key in ("vmid", "maxcpu", "maxmem"):
                    if not isinstance(vm.get(key), int):
                        raise ValueError("Invalid inventory resources")
            body = json.dumps(payload).encode()
            status = 200
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            body = b'{"error":"No supported verified rehearsal receipt is available"}'
            status = 503
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def list_directory(self, path):
        self.send_error(404)
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--receipt", default=os.environ.get("HV2PVE_UI_RECEIPT"))
    parser.add_argument("--workspace-dir", type=Path, default=os.environ.get("HV2PVE_WORKSPACE_DIR"))
    parser.add_argument("--inventory", type=Path, default=os.environ.get("HV2PVE_INVENTORY_FILE"))
    parser.add_argument("--public-origin", default=os.environ.get("HV2PVE_PUBLIC_ORIGIN"))
    parser.add_argument("--static-dir", type=Path, default=Path(__file__).resolve().parents[1] / "ui" / "dist")
    args = parser.parse_args()
    if not (args.static_dir / "index.html").is_file():
        parser.error("Build the UI first: cd ui && npm ci && npm run build")
    origins = {f"http://{args.bind}:{args.port}"}
    if args.bind == "127.0.0.1":
        origins.add(f"http://localhost:{args.port}")
    if args.public_origin:
        origins.add(args.public_origin)
    workspace = Workspace(args.workspace_dir, args.inventory) if args.workspace_dir else None
    server = ThreadingHTTPServer((args.bind, args.port), partial(
        Handler, directory=str(args.static_dir.resolve()),
        workspace=workspace, origins=origins,
        receipt=Path(args.receipt).resolve() if args.receipt else None))
    print(f"Read-only UI: http://{args.bind}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
