"""
Potpie discovery — port allocation and session tracking via ports-allocator.

This module is backed by the standalone ports-allocator library:
    https://github.com/intel-sandbox/ports-allocator

Python API::

    from potpie.discovery import PortManager

    manager = PortManager()
    port = manager.allocate("neo4j", workspace="/path/to/project")

For shell scripts use the ``ports-allocator`` CLI directly::

    ports-allocator allocate neo4j --workspace /path/to/project
    ports-allocator stop --workspace /path/to/project
"""

from ports_allocator import PortManager, PortAllocator, PortExhaustedError, SessionData

__all__ = [
    "PortManager",
    "PortAllocator",
    "PortExhaustedError",
    "SessionData",
]
