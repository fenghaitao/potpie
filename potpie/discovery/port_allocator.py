"""
DEPRECATED: PortAllocator has been replaced by ports_allocator.PortAllocator.

    from ports_allocator import PortAllocator
"""
from ports_allocator import PortAllocator, PortExhaustedError

__all__ = ["PortAllocator", "PortExhaustedError"]
