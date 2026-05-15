#!/usr/bin/env python3
"""potpie_mcp.py — MCP server exposing potpie intelligence tools over stdio or SSE.

Architecture:
  - FastMCP handles the JSON-RPC 2.0 protocol and transport
  - PotpieRuntime initialized ONCE at startup; shared across all client connections
  - 5 lifecycle tools registered as typed @mcp.tool() decorators
  - All ToolService (intelligence/tools/) LangChain StructuredTools are
    registered dynamically with their Pydantic schemas

Transports:
  stdio            — spawned per-session by the MCP client (default)
  sse              — long-lived HTTP server; init cost paid once, all clients share it
  streamable-http  — stateless HTTP per-request variant

Usage
-----
    # stdio (MCP client spawns the process)
    potpie-mcp start

    # SSE — start once, connect multiple clients
    potpie-mcp start --transport sse --port 13100
    potpie-mcp start --transport sse --port 13100 --background
    potpie-mcp stop

MCP client config (.vscode/mcp.json):

  stdio:
    {
      "servers": {
        "potpie": {
          "type": "stdio",
          "command": "/path/to/potpie/.venv/bin/potpie-mcp",
          "args": ["start"],
          "cwd": "/path/to/potpie"
        }
      }
    }

  SSE (recommended — init cost paid only once):
    {
      "servers": {
        "potpie": {
          "type": "sse",
          "url": "http://127.0.0.1:13100/sse"
        }
      }
    }
"""
from __future__ import annotations

import asyncio
import os
import signal
import sys
import traceback
from pathlib import Path
from typing import Any

import typer

# ---------------------------------------------------------------------------
# Bootstrap: load .env, patch sys.path
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent
_ENV_FILE = _HERE / ".env"
if _ENV_FILE.exists():
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(_ENV_FILE, override=False)

if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

_USER_ID: str = os.environ.get(
    "POTPIE_USER_ID", os.environ.get("defaultUsername", "defaultuser")
)
_USER_EMAIL: str = f"{_USER_ID}@potpie.ai"

# ---------------------------------------------------------------------------
# FastMCP instance
# ---------------------------------------------------------------------------
from mcp.server.fastmcp import FastMCP  # type: ignore  # noqa: E402

mcp = FastMCP(
    name="potpie",
    instructions=(
        "Provides potpie code-graph intelligence tools. "
        "Use parse_repo to index a local repository, list_projects to discover "
        "available project IDs, and the KG/code query tools for code intelligence. "
        "Simics DML register and capability analysis tools are also available."
    ),
)

# Module-level runtime state set during _run_server()
_state: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _to_dict(obj: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: _to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_dict(i) for i in obj]
    if hasattr(obj, "model_dump"):
        return _to_dict(obj.model_dump())
    if hasattr(obj, "__dict__"):
        return _to_dict({k: v for k, v in obj.__dict__.items() if not k.startswith("_")})
    return str(obj)


def _rt():
    rt = _state.get("rt")
    if rt is None:
        raise RuntimeError("PotpieRuntime not initialized — is the server started?")
    return rt


# ---------------------------------------------------------------------------
# Lifecycle tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def verify_connections() -> dict:
    """Verify potpie runtime connections to Postgres, Neo4j, and Redis."""
    try:
        rt = _rt()
        return await rt.verify_connections()
    except Exception as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------------------
# Dynamic ToolService tool registration
# ---------------------------------------------------------------------------

def _make_arg_model(tool_id: str, input_schema: dict[str, Any]) -> type:
    """Build an ArgModelBase subclass from a JSON Schema dict.

    FastMCP uses fn_metadata.arg_model to validate tool call arguments before
    dispatching to the wrapped function.  For **kwargs wrappers the auto-generated
    model has a single required ``kwargs: dict`` field, which breaks every call.
    We replace it with a model derived from the LangChain tool's own JSON Schema.
    """
    from pydantic import create_model, Field as PydanticField
    from mcp.server.fastmcp.utilities.func_metadata import ArgModelBase

    _TYPE_MAP: dict[str, Any] = {
        "string": str,
        "integer": int,
        "number": float,
        "boolean": bool,
        "array": list,
        "object": dict,
    }

    props: dict[str, Any] = input_schema.get("properties", {})
    required: set[str] = set(input_schema.get("required", []))
    field_defs: dict[str, Any] = {}

    for fname, fschema in props.items():
        ftype: Any = _TYPE_MAP.get(fschema.get("type", ""), Any)
        desc: str = fschema.get("description", "")
        if fname in required:
            field_defs[fname] = (ftype, PydanticField(description=desc))
        else:
            default = fschema.get("default", None)
            field_defs[fname] = (ftype, PydanticField(default=default, description=desc))

    return create_model(f"{tool_id}Arguments", __base__=ArgModelBase, **field_defs)


def _register_tool_service_tools(tool_service: Any) -> int:
    """Register all LangChain StructuredTools from ToolService with FastMCP.

    Each tool is wrapped as an async callable and registered via mcp.add_tool().
    The Pydantic args_schema from the StructuredTool is extracted and patched
    directly onto the FastMCP Tool.parameters field so MCP clients see the
    correct input schema.

    Returns the number of tools successfully registered.
    """
    count = 0
    for tool_id, lt in tool_service.tools.items():
        try:
            # Build JSON Schema from the LangChain tool's Pydantic args_schema
            input_schema: dict[str, Any] = {"type": "object", "properties": {}}
            if hasattr(lt, "args_schema") and lt.args_schema:
                try:
                    raw = lt.args_schema.schema()
                    input_schema = {
                        "type": "object",
                        "properties": raw.get("properties", {}),
                        "required": raw.get("required", []),
                    }
                except Exception:
                    pass

            # Create a closure that captures the specific LangChain tool
            def _make_wrapper(langchain_tool: Any, tid: str):
                async def _tool_fn(**kwargs: Any) -> Any:
                    try:
                        # Call the underlying coroutine directly for async tools,
                        # bypassing LangChain's ainvoke pipeline (callbacks, validation)
                        # which can fail in nested-async / MCP server contexts.
                        coroutine = getattr(langchain_tool, "coroutine", None)
                        if coroutine is not None:
                            result = await coroutine(**kwargs)
                        else:
                            result = await asyncio.to_thread(langchain_tool.invoke, kwargs)
                        return _to_dict(result)
                    except Exception as exc:
                        print(
                            f"Error in tool {tid}: {exc}\n{traceback.format_exc()}",
                            file=sys.stderr, flush=True,
                        )
                        return {"error": str(exc), "traceback": traceback.format_exc()}

                _tool_fn.__name__ = tid
                _tool_fn.__doc__ = langchain_tool.description or langchain_tool.name or tid
                return _tool_fn

            wrapper = _make_wrapper(lt, tool_id)
            desc = lt.description or lt.name or tool_id
            mcp.add_tool(wrapper, name=tool_id, description=desc)

            # Patch both the JSON Schema (for MCP clients) and the internal
            # fn_metadata.arg_model (for FastMCP's own argument validation).
            # Without the arg_model patch, FastMCP validates against a model with
            # a single required `kwargs: dict` field (from the **kwargs signature),
            # causing a ValidationError on every tool call.
            registered = mcp._tool_manager._tools.get(tool_id)
            if registered is not None:
                registered.parameters = input_schema
                registered.fn_metadata.arg_model = _make_arg_model(tool_id, input_schema)

            count += 1
        except Exception as exc:
            print(
                f"Warning: could not register tool {tool_id!r}: {exc}",
                file=sys.stderr,
            )

    return count


# ---------------------------------------------------------------------------
# Server startup coroutine
# ---------------------------------------------------------------------------

async def _run_server(
    user_id: str,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 13100,
) -> None:
    """Initialize PotpieRuntime, register tools, and run the FastMCP server."""
    global _USER_ID, _USER_EMAIL  # noqa: PLW0603
    _USER_ID = user_id
    _USER_EMAIL = f"{user_id}@potpie.ai"

    from potpie.config import RuntimeConfig
    from potpie.runtime import PotpieRuntime

    config = RuntimeConfig.from_env()
    rt = PotpieRuntime(config)
    await rt.initialize()
    _state["rt"] = rt

    # Register ToolService tools (non-fatal if DB is not reachable yet)
    tool_session = None
    try:
        tool_session = rt.db.get_session()
        from app.modules.intelligence.tools.tool_service import ToolService

        ts = ToolService(tool_session, user_id)
        n = _register_tool_service_tools(ts)
        _state["tool_session"] = tool_session
        print(f"Registered {n} ToolService tools.", file=sys.stderr, flush=True)
    except Exception as exc:
        print(
            f"Warning: ToolService init failed: {exc} — intelligence tools unavailable.",
            file=sys.stderr,
            flush=True,
        )
        if tool_session is not None:
            try:
                tool_session.close()
            except Exception:
                pass

    # Configure host/port for HTTP-based transports
    mcp.settings.host = host
    mcp.settings.port = port

    transport_label = {"stdio": "stdio", "sse": f"SSE on {host}:{port}/sse", "streamable-http": f"StreamableHTTP on {host}:{port}/mcp"}.get(transport, transport)
    print(f"Potpie MCP Server running ({transport_label}).", file=sys.stderr, flush=True)
    try:
        if transport in ("sse", "streamable-http"):
            import uvicorn
            starlette_app = mcp.sse_app() if transport == "sse" else mcp.streamable_http_app()
            config = uvicorn.Config(
                starlette_app,
                host=host,
                port=port,
                log_level="warning",
                # Force-close SSE/HTTP streaming connections on SIGTERM immediately.
                # Without this, uvicorn tries to send a new HTTP response to already-
                # streaming SSE connections, causing:
                #   RuntimeError: Expected 'http.response.body', got 'http.response.start'
                timeout_graceful_shutdown=0,
            )
            server = uvicorn.Server(config)
            await server.serve()
        else:
            await mcp.run_stdio_async()
    finally:
        if _state.get("tool_session") is not None:
            try:
                _state["tool_session"].close()
            except Exception:
                pass
        await rt.close()


# ---------------------------------------------------------------------------
# Typer CLI
# ---------------------------------------------------------------------------

def _write_env_var(env_file: Path, key: str, value: str) -> None:
    """Update or append ``KEY=value`` in an .env file.

    Reads existing lines, replaces the matching key in-place if found,
    otherwise appends it.  Creates the file if it does not exist yet.
    """
    line_out = f"{key}={value}\n"
    if env_file.exists():
        lines = env_file.read_text().splitlines(keepends=True)
        prefix = f"{key}="
        replaced = False
        for i, line in enumerate(lines):
            if line.lstrip().startswith(prefix):
                lines[i] = line_out
                replaced = True
                break
        if not replaced:
            lines.append(line_out)
        env_file.write_text("".join(lines))
    else:
        env_file.write_text(line_out)


def _remove_env_var(env_file: Path, *keys: str) -> None:
    """Remove one or more ``KEY=value`` lines from an .env file.

    Lines whose stripped form starts with any of the given keys followed by
    ``=`` are deleted.  A missing file is silently ignored.
    """
    if not env_file.exists():
        return
    prefixes = tuple(f"{k}=" for k in keys)
    lines = env_file.read_text().splitlines(keepends=True)
    kept = [l for l in lines if not l.lstrip().startswith(prefixes)]
    if len(kept) != len(lines):
        env_file.write_text("".join(kept))


_DEFAULT_PORT = int(os.environ.get("POTPIE_MCP_PORT", "13100"))
_DEFAULT_HOST = os.environ.get("POTPIE_MCP_HOST", "127.0.0.1")

_cli = typer.Typer(
    name="potpie-mcp",
    help="Potpie MCP server — exposes potpie intelligence tools over stdio or SSE.",
    add_completion=False,
)

# Public alias used by the [project.scripts] entry point.
cli = _cli

_PID_FILE = _HERE / ".mcp_server.pid"


@_cli.command()
def start(
    user_id: str = typer.Option(
        _USER_ID,
        "--user-id", "-u",
        envvar="POTPIE_USER_ID",
        help="User ID for tool service context.",
    ),
    transport: str = typer.Option(
        "stdio",
        "--transport", "-t",
        envvar="POTPIE_MCP_TRANSPORT",
        help="Transport: stdio | sse | streamable-http.",
    ),
    host: str = typer.Option(
        _DEFAULT_HOST,
        "--host",
        envvar="POTPIE_MCP_HOST",
        help="Bind host for sse/streamable-http transports.",
    ),
    port: int = typer.Option(
        _DEFAULT_PORT,
        "--port", "-p",
        envvar="POTPIE_MCP_PORT",
        help="Bind port for sse/streamable-http transports.",
    ),
    background: bool = typer.Option(
        False,
        "--background", "-b",
        help="Fork to background and write PID to .mcp_server.pid.",
    ),
) -> None:
    """Initialize PotpieRuntime and start the FastMCP server.

    Transport choices:
      stdio            MCP client spawns this process (default).
      sse              Long-lived HTTP/SSE server on --host:--port/sse.
                       Recommended: init cost paid once, all clients share runtime.
      streamable-http  Stateless HTTP variant on --host:--port/mcp.

    When --background is set the server forks to a background process and
    writes its PID to .mcp_server.pid so that 'stop' can terminate it.
    """
    if transport not in ("stdio", "sse", "streamable-http"):
        typer.echo(f"Unknown transport {transport!r}. Choose: stdio | sse | streamable-http", err=True)
        raise typer.Exit(code=1)

    # Persist the active host/port to .env so other tools can discover them.
    if transport in ("sse", "streamable-http"):
        _write_env_var(_ENV_FILE, "POTPIE_MCP_HOST", host)
        _write_env_var(_ENV_FILE, "POTPIE_MCP_PORT", str(port))

    if background:
        pid = os.fork()
        if pid > 0:
            _PID_FILE.write_text(str(pid))
            typer.echo(f"Potpie MCP server started in background (PID {pid}).")
            if transport != "stdio":
                typer.echo(f"Listening on {host}:{port} ({transport}).")
            typer.echo(f"PID file: {_PID_FILE}")
            raise typer.Exit()
        # Child continues below — detach from parent's stdio so that callers
        # using subprocess.run(capture_output=True) get EOF when the parent exits.
        os.setsid()
        _log_file = _HERE / ".mcp_server.log"
        log_fd = os.open(str(_log_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        devnull_r = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull_r, 0)
        os.dup2(log_fd, 1)
        os.dup2(log_fd, 2)
        os.close(devnull_r)
        os.close(log_fd)

    try:
        asyncio.run(_run_server(user_id, transport=transport, host=host, port=port))
    except KeyboardInterrupt:
        pass
    finally:
        if _PID_FILE.exists():
            try:
                _PID_FILE.unlink()
            except OSError:
                pass


@_cli.command()
def stop() -> None:
    """Stop a background Potpie MCP server started with 'start --background'.

    Reads the PID from .mcp_server.pid in the same directory as this script
    and sends SIGTERM to the process.
    """
    if not _PID_FILE.exists():
        typer.echo(
            f"No PID file found at {_PID_FILE}. "
            "Is the server running in background mode?",
            err=True,
        )
        raise typer.Exit(code=1)

    pid_text = _PID_FILE.read_text().strip()
    if not pid_text.isdigit():
        typer.echo(f"PID file contains invalid value: {pid_text!r}", err=True)
        raise typer.Exit(code=1)

    pid = int(pid_text)
    try:
        os.kill(pid, signal.SIGTERM)
        _PID_FILE.unlink(missing_ok=True)
        _remove_env_var(_ENV_FILE, "POTPIE_MCP_HOST", "POTPIE_MCP_PORT")
        typer.echo(f"Sent SIGTERM to Potpie MCP server (PID {pid}).")
    except ProcessLookupError:
        typer.echo(f"No process with PID {pid}. Removing stale PID file.")
        _PID_FILE.unlink(missing_ok=True)
        _remove_env_var(_ENV_FILE, "POTPIE_MCP_HOST", "POTPIE_MCP_PORT")
        raise typer.Exit(code=1)
    except PermissionError:
        typer.echo(f"Permission denied sending signal to PID {pid}.", err=True)
        raise typer.Exit(code=1)


if __name__ == "__main__":
    _cli()
