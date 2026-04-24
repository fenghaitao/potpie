"""
Discovery client backed by ports_allocator (no HTTP server required).

The old DiscoveryClient communicated with a FastAPI daemon over HTTP.
This replacement queries the local ports_allocator session store directly,
eliminating the need for a running server process.

Typical usage::

    from potpie.discovery.client import DiscoveryClient

    client = DiscoveryClient(workspace="/path/to/repo")
    info = client.get_session("user@host")
    if info:
        os.environ["POSTGRES_SERVER"] = info["postgres_server"]
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ports_allocator import PortManager


_SERVICES = (
    "postgres",
    "redis",
    "neo4j_bolt",
    "neo4j_http",
    "api",
    "phoenix",
    "phoenix_grpc",
)


class DiscoveryClient:
    """Thin wrapper around PortManager for session discovery (no HTTP required)."""

    def __init__(self, workspace: Optional[str] = None) -> None:
        self._pm = PortManager()
        self._workspace = workspace or os.getcwd()

    @classmethod
    def find(
        cls,
        repo_root: Path,
        session_key: Optional[str] = None,  # kept for API compatibility; unused
    ) -> Optional["DiscoveryClient"]:
        """Return a DiscoveryClient for *repo_root*, or ``None`` if no ports are allocated."""
        client = cls(workspace=str(repo_root))
        ports = {svc: client._pm.get(svc, workspace=client._workspace) for svc in _SERVICES}
        if not any(ports.values()):
            return None
        return client

    def get_session(self, session_id: str) -> Optional[dict]:
        """Return a session dict compatible with the old HTTP API, or ``None``."""
        ports = {svc: self._pm.get(svc, workspace=self._workspace) for svc in _SERVICES}
        if not any(ports.values()):
            return None

        pg_port = ports.get("postgres") or 0
        redis_port = ports.get("redis") or 0
        bolt_port = ports.get("neo4j_bolt") or 0
        http_port = ports.get("neo4j_http") or 0
        api_port = ports.get("api") or 0
        phoenix_port = ports.get("phoenix") or 0
        phoenix_grpc_port = ports.get("phoenix_grpc") or 0

        pg_password = os.environ.get("POSTGRES_PASSWORD", "mysecretpassword")
        redis_host = os.environ.get("REDISHOST", "127.0.0.1")

        return {
            "session_id": session_id,
            "ports": {
                "postgres": pg_port,
                "redis": redis_port,
                "neo4j_bolt": bolt_port,
                "neo4j_http": http_port,
                "api": api_port,
                "phoenix": phoenix_port,
                "phoenix_grpc": phoenix_grpc_port,
            },
            "postgres_server": (
                f"postgresql://postgres:{pg_password}@localhost:{pg_port}"
                f"/momentum?gssencmode=disable"
            ) if pg_port else "",
            "neo4j_uri": f"bolt://127.0.0.1:{bolt_port}" if bolt_port else "",
            "redis_url": f"redis://{redis_host}:{redis_port}/0" if redis_port else "",
        }

    def list_sessions(self) -> list:
        """Return a list containing the current session, or an empty list."""
        session = self.get_session("")
        return [session] if session else []

    # ------------------------------------------------------------------
    # Legacy HTTP-style stubs (kept for call-site compatibility)
    # ------------------------------------------------------------------

    def health(self) -> Optional[dict]:
        """Return a health-like dict (no HTTP involved)."""
        sessions = self._pm.list_sessions()
        return {"status": "ok", "active_sessions": len(sessions)}

    def heartbeat(self, session_id: str) -> Optional[dict]:
        """No-op: ports-allocator uses PID-based staleness detection, not heartbeats."""
        return {"ok": True}

    def register_pids(self, session_id: str, pids: dict) -> Optional[dict]:
        """No-op: PID registration is optional in ports-allocator."""
        return {"ok": True}

    def delete_session(self, session_id: str) -> Optional[dict]:
        """Release all service sessions for this workspace."""
        count = self._pm.stop(workspace=self._workspace)
        return {"released": count}


from __future__ import annotations


