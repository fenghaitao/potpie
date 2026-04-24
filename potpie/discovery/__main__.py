"""Entry point for `python -m potpie.discovery`.

The HTTP discovery server has been replaced by the ports-allocator library.
Port allocation is now done directly via the `ports-allocator` CLI or Python API.

Usage examples:

    # Allocate a port for a service in a workspace
    ports-allocator allocate neo4j --workspace /path/to/project

    # Look up an allocated port
    ports-allocator get neo4j --workspace /path/to/project

    # Release all sessions for a workspace
    ports-allocator stop --workspace /path/to/project

    # List active sessions
    ports-allocator list
"""
import sys


def main() -> None:
    print(
        "INFO: The potpie Discovery Server has been replaced by ports-allocator.\n"
        "Use the 'ports-allocator' CLI for port allocation and session management.\n"
        "See: https://github.com/intel-sandbox/ports-allocator",
        file=sys.stderr,
    )
    sys.exit(0)


if __name__ == "__main__":
    main()
