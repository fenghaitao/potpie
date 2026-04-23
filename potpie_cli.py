#!/usr/bin/env python3
"""
Potpie CLI - Complete command-line interface for code intelligence

Combines both graph construction and agent interactions in a single tool.
"""
import asyncio
import json
import os
import sys
import uuid
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

# Load .env file before importing potpie
from dotenv import load_dotenv
load_dotenv(override=False)

def _apply_session_ports() -> None:
    """Verify backend services are healthy and sync their ports into os.environ + .env.

    Discovery Server available, all services healthy:
        → update .env if any port differs, apply to os.environ, continue.
    Discovery Server unavailable:
        → print instructions to run start.sh and exit.
    Discovery Server available but a service is unhealthy:
        → print instructions to run stop.sh --force && start.sh and exit.
    """
    import json as _json
    import socket as _socket
    import urllib.request as _ur
    import re as _re

    _repo_root = Path(__file__).parent
    _user = os.environ.get("USER") or os.environ.get("LOGNAME", "")
    if not _user:
        return
    try:
        _host = _socket.gethostname().split(".")[0]
    except Exception:
        _host = "localhost"
    _session_key = f"{_user}@{_host}"
    _disco_file = _repo_root / ".potpie-sessions" / f"{_session_key}.discovery"
    _env_file = _repo_root / ".env"

    # ── helpers ───────────────────────────────────────────────────────────────

    def _http_get(url: str, timeout: int = 5) -> dict | None:
        try:
            with _ur.urlopen(url, timeout=timeout) as resp:
                return _json.loads(resp.read())
        except Exception:
            return None

    def _port_open(port: int) -> bool:
        try:
            with _socket.create_connection(("127.0.0.1", port), timeout=2):
                return True
        except OSError:
            return False

    def _get_discovery_port() -> int | None:
        if not _disco_file.exists():
            return None
        try:
            meta = _json.loads(_disco_file.read_text())
            port = meta.get("port")
            pid  = meta.get("pid")
            if not port or not pid:
                return None
            os.kill(pid, 0)   # raises if PID gone
            return port
        except Exception:
            return None

    def _dotenv_set(key: str, value: str) -> None:
        """Update or append a key=value line in .env."""
        if not _env_file.exists():
            return
        text = _env_file.read_text()
        pattern = rf"^{_re.escape(key)}=.*"
        replacement = f"{key}={value}"
        if _re.search(pattern, text, flags=_re.MULTILINE):
            text = _re.sub(pattern, replacement, text, flags=_re.MULTILINE)
        else:
            text = text.rstrip("\n") + f"\n{replacement}\n"
        _env_file.write_text(text)

    def _apply_from_session(s: dict) -> None:
        """Push session values into os.environ and keep .env in sync."""
        updates: dict[str, str] = {}
        if s.get("postgres_server"):
            updates["POSTGRES_SERVER"] = s["postgres_server"]
        if s.get("neo4j_uri"):
            updates["NEO4J_URI"] = s["neo4j_uri"]
        if s.get("redis_url"):
            updates["BROKER_URL"] = s["redis_url"]
        ports = s.get("ports") or {}
        if ports.get("redis"):
            updates["REDISPORT"] = str(ports["redis"])
            updates["REDISHOST"] = "127.0.0.1"
        if ports.get("neo4j_http"):
            updates["NEO4J_HTTP_PORT"] = str(ports["neo4j_http"])
        if ports.get("api"):
            updates["API_PORT"] = str(ports["api"])
            updates["API_URL"] = f"http://localhost:{ports['api']}"
        for key, val in updates.items():
            if os.environ.get(key) != val:
                os.environ[key] = val
                _dotenv_set(key, val)

    # ── check Discovery Server ────────────────────────────────────────────────

    disco_port = _get_discovery_port()
    if disco_port is None:
        print(
            "ERROR: Potpie backend is not running.\n"
            "  Start it with:  bash singularity/start.sh\n"
            "  Then re-run this command.",
            file=sys.stderr,
        )
        sys.exit(1)

    session = _http_get(f"http://127.0.0.1:{disco_port}/session/{_session_key}")
    if session is None:
        print(
            "ERROR: Discovery Server is running but has no session for this user.\n"
            "  Start the backend with:  bash singularity/start.sh\n"
            "  Then re-run this command.",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── health-check each allocated service ───────────────────────────────────

    ports = session.get("ports") or {}
    api_port = ports.get("api")
    unhealthy: list[str] = []

    if not _port_open(ports.get("postgres", 0)):
        unhealthy.append("postgres")
    if not _port_open(ports.get("redis", 0)):
        unhealthy.append("redis")
    if not _port_open(ports.get("neo4j_bolt", 0)):
        unhealthy.append("neo4j")
    if api_port:
        # Retry the API health check to tolerate transient slowness (e.g.
        # gunicorn worker restart, slow lifespan startup, or a git subprocess
        # still running in the /health handler on the first request).
        # 5 attempts × (10 s timeout + 3 s sleep) = up to ~65 s total budget.
        import time as _time
        _api_ok = False
        for _attempt in range(5):
            if _http_get(f"http://127.0.0.1:{api_port}/health", timeout=10):
                _api_ok = True
                break
            if _attempt < 4:
                _time.sleep(3)
        if not _api_ok:
            unhealthy.append("api")

    if unhealthy:
        print(
            f"ERROR: The following backend services are not healthy: {', '.join(unhealthy)}\n"
            "  Clean up and restart:\n"
            "    bash singularity/stop.sh --force\n"
            "    bash singularity/start.sh\n"
            "  Then re-run this command.",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── all healthy → apply ports ─────────────────────────────────────────────
    _apply_from_session(session)

import click
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from potpie import PotpieRuntime
from potpie.agents.context import ChatContext
from potpie.types import ProjectStatus

console = Console()


def _verbose_skill_stream_callback() -> Callable[[str], None]:
    """Line writer for StreamingLocalSkillScriptExecutor (subprocess reader threads).

    Avoids Rich and the asyncio loop: Rich Console is not thread-safe, and
    marshaling with call_soon_threadsafe can stall if the loop does not get
    enough turns while a tool is blocked in asyncio.to_thread.
    """
    lock = threading.Lock()

    def write_line(line: str) -> None:
        with lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    return write_line


# ============================================================================
# STREAMING EXECUTOR
# ============================================================================

from pydantic_ai_skills.local import LocalSkillScriptExecutor  # noqa: E402
from pydantic_ai_skills.exceptions import SkillScriptExecutionError  # noqa: E402


class StreamingLocalSkillScriptExecutor(LocalSkillScriptExecutor):
    """Subclass of LocalSkillScriptExecutor that streams output line-by-line via a callback."""

    def __init__(
        self,
        callback: Callable[[str], None],
        python_executable: str | Path | None = None,
        timeout: int = 30,
    ) -> None:
        super().__init__(python_executable=python_executable, timeout=timeout)
        self._callback = callback

    async def run(self, script, args: dict[str, Any] | None = None) -> Any:
        if script.uri is None:
            raise SkillScriptExecutionError(f"Script '{script.name}' has no URI for subprocess execution")

        script_path = Path(script.uri)
        cmd = [self._python_executable, "-u", str(script_path)]

        if args:
            for key, value in args.items():
                if isinstance(value, bool):
                    if value:
                        cmd.append(f'--{key}')
                elif isinstance(value, list):
                    for item in value:
                        cmd.append(f'--{key}')
                        cmd.append(str(item))
                elif value is not None:
                    cmd.append(f'--{key}')
                    cmd.append(str(value))

        cwd = str(script_path.parent)
        lines: list[str] = []
        callback = self._callback

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                universal_newlines=True,  # text mode: \r treated as line ending
                encoding='utf-8',
                errors='replace',
            )
        except OSError as exc:
            raise SkillScriptExecutionError(
                f"Failed to launch script '{script.name}' with python executable '{self._python_executable}'"
            ) from exc

        def _run_with_streaming(proc) -> int:
            """Run subprocess in a thread, streaming output via callback."""
            import threading

            # Synchronize access to shared `lines` across threads.
            lock = threading.Lock()

            def _read_stdout(stream):
                for line in iter(stream.readline, ''):
                    line = line.rstrip('\r\n')
                    if line.strip():
                        # Protect only the shared `lines` list with the lock.
                        with lock:
                            lines.append(line)
                        # Invoke the callback outside the critical section to avoid blocking both readers.
                        callback(line)

            def _read_stderr(stream):
                for line in iter(stream.readline, ''):
                    line = line.rstrip('\r\n')
                    if line.strip():
                        msg = "[stderr] " + line
                        # Protect only the shared `lines` list with the lock.
                        with lock:
                            lines.append(msg)
                        # Invoke the callback outside the critical section to avoid blocking both readers.
                        callback(msg)

            t_out = threading.Thread(target=_read_stdout, args=(proc.stdout,))
            t_err = threading.Thread(target=_read_stderr, args=(proc.stderr,))
            t_out.start()
            t_err.start()
            t_out.join()
            t_err.join()
            proc.wait()
            return proc.returncode

        try:
            returncode = await asyncio.wait_for(
                asyncio.to_thread(_run_with_streaming, proc),
                timeout=self.timeout,
            )
        except asyncio.TimeoutError:
            # On timeout, ensure the subprocess is terminated and reaped,
            # and that its pipes are closed so background reader threads exit.
            try:
                proc.kill()
            except ProcessLookupError:
                # Process may already have exited between timeout and kill.
                pass

            # Wait for the process to terminate and be reaped in a thread,
            # so we don't block the event loop.
            try:
                await asyncio.to_thread(proc.wait)
            except Exception:
                # Best-effort cleanup; don't mask the original timeout.
                pass

            # Close pipes so reader threads see EOF and can exit.
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None and not stream.closed:
                        stream.close()
                except Exception:
                    # Ignore errors during cleanup.
                    pass
            raise SkillScriptExecutionError(
                f"Script '{script.name}' timed out after {self.timeout} seconds"
            )
        except OSError as e:
            raise SkillScriptExecutionError(f"Failed to execute script '{script.name}': {e}") from e

        output = "\n".join(lines)

        if returncode != 0:
            output += f"\n\nScript exited with code {returncode}"

        return output.strip() or "(no output)"


# ============================================================================
# GLOBAL CONTEXT & CONFIGURATION
# ============================================================================

class CLIContext:
    """Shared context for CLI commands."""

    def __init__(self):
        self.runtime: Optional[PotpieRuntime] = None
        self.default_user_id = "defaultuser"  # Use existing default user from backend
        self.config_dir = Path.home() / ".potpie"
        self.config_file = self.config_dir / "config.yaml"

    async def get_runtime(self, enable_logfire: bool = True) -> PotpieRuntime:
        """Get or initialize runtime."""
        if self.runtime is None:
            if enable_logfire:
                from app.modules.intelligence.tracing.logfire_tracer import initialize_logfire_tracing
                initialize_logfire_tracing()
            self.runtime = PotpieRuntime.from_env()
            await self.runtime.initialize()
        return self.runtime


ctx_obj = CLIContext()


# ============================================================================
# MAIN CLI GROUP
# ============================================================================

@click.group()
@click.version_option(version="0.1.0")
def cli():
    """
    \U0001f916 Potpie CLI - Code Intelligence at Your Fingertips

    Build knowledge graphs and chat with your codebase from the command line.

    Examples:
        potpie-cli parse repo /path/to/repo         # Build knowledge graph
        potpie-cli lightrag ingest                  # Neo4j -> LightRAG (last project)
        potpie-cli lightrag query -q "..."          # Query ingested LightRAG graph
        potpie-cli graph-rag query -q "..."         # Neo4j graph RAG (no LightRAG disk)
        potpie-cli projects list                    # Show your project IDs (Postgres)
        potpie-cli chat --project <project-id>      # Interactive chat
        potpie-cli ask "How does auth work?" -p <id> # One-shot question
        potpie-cli agents                           # List available agents
        potpie-cli cache stats                      # Inference cache summary
        potpie-cli cache clean --inference-expired  # Drop stale inference rows
    """
    _apply_session_ports()



# ============================================================================
# PARSING COMMANDS (Knowledge Graph Construction)
# ============================================================================


def _resolve_lightrag_project_id_cli(project_id: Optional[str]) -> str:
    """Resolve project ID for LightRAG CLI (arg → LIGHTRAG_PROJECT_ID → last parse)."""
    from app.core.config_provider import config_provider

    if project_id:
        return project_id
    pid = config_provider.get_lightrag_project_id()
    if pid:
        return pid
    pid = _get_last_project()
    if pid:
        return pid
    console.print(
        "[yellow]No project ID: set LIGHTRAG_PROJECT_ID in .env, use -p, "
        "or parse a repo first.[/yellow]"
    )
    console.print("Or: potpie-cli projects list")
    raise click.Abort()


@cli.group()
def parse():
    """Parse repositories and build knowledge graphs."""
    pass


@parse.command(name="repo")
@click.argument('repo_path', type=click.Path(exists=True))
@click.option('--branch', '-b', default=None, help='Branch name (defaults to current git branch)')
@click.option('--user-id', '-u', default=None, help='User ID (defaults to cli-user)')
@click.option('--cleanup/--no-cleanup', default=True, help='Clean up existing graph')
@click.option('--watch', '-w', is_flag=True, help='Watch for changes and re-parse')
@click.option('--force', '-f', is_flag=True, help='Force reparse even if commit has not changed')
@click.option(
    "--lightrag/--no-lightrag",
    "lightrag_ingest",
    default=None,
    help="After inference: run LightRAG ingest (--lightrag), skip it (--no-lightrag), "
    "or omit to follow LIGHTRAG_INGEST_ENABLED in .env.",
)
def parse_repo(
    repo_path: str,
    branch: Optional[str],
    user_id: Optional[str],
    cleanup: bool,
    watch: bool,
    force: bool,
    lightrag_ingest: Optional[bool],
):
    """
    Parse a repository and build its knowledge graph.

    If the repo is already parsed at the current commit, Potpie skips work unless
    you pass --force (e.g. after cache clean or LLM/batching changes).

    Examples:
        potpie-cli parse repo /path/to/myproject
        potpie-cli parse repo ~/code/app --branch develop
        potpie-cli parse repo . --no-cleanup
        potpie-cli parse repo . --force
        potpie-cli parse repo . --lightrag
        potpie-cli parse repo . --no-lightrag
    """
    # Auto-detect current git branch if not specified
    if branch is None:
        try:
            from git import Repo as GitRepo
            branch = GitRepo(repo_path).active_branch.name
        except Exception:
            branch = 'main'
    asyncio.run(
        _parse_repo(
            repo_path,
            branch,
            user_id or ctx_obj.default_user_id,
            cleanup,
            watch,
            force,
            lightrag_ingest,
        )
    )


async def _parse_repo(
    repo_path: str,
    branch: str,
    user_id: str,
    cleanup: bool,
    watch: bool,
    force: bool = False,
    lightrag_ingest: Optional[bool] = None,
):
    """Implementation of parse repo command."""
    try:
        runtime = await ctx_obj.get_runtime()
        repo_path = str(Path(repo_path).expanduser().resolve())
        repo_name = Path(repo_path).name

        # Auto-detect current HEAD commit for change detection
        commit_id = None
        try:
            from git import Repo as GitRepo
            commit_id = GitRepo(repo_path).head.commit.hexsha
        except Exception:
            pass

        from app.core.config_provider import config_provider

        if lightrag_ingest is True:
            lr_line = "[bold cyan]LightRAG ingest:[/bold cyan] Yes [dim](--lightrag)[/dim]"
        elif lightrag_ingest is False:
            lr_line = "[bold cyan]LightRAG ingest:[/bold cyan] No [dim](--no-lightrag)[/dim]"
        else:
            env_on = config_provider.is_lightrag_ingest_enabled()
            lr_line = (
                f"[bold cyan]LightRAG ingest:[/bold cyan] "
                f"{'Yes' if env_on else 'No'} [dim](from LIGHTRAG_INGEST_ENABLED)[/dim]"
            )

        # --force: bypass commit change detection by not passing commit_id to register
        # ── Early validation: DML SCIP requires dlsconfig.json ─────────────
        _potpieallowed_path = Path(repo_path) / ".potpieallowed.json"
        if _potpieallowed_path.exists():
            try:
                import json as _json
                _cfg = _json.loads(_potpieallowed_path.read_text(encoding="utf-8"))
                _lang_globs = _cfg.get("language", [])
                _dml_enabled = any(g.strip().endswith(".dml") for g in _lang_globs)
                if _dml_enabled:
                    _dlsconfig = Path(repo_path) / "dlsconfig.json"
                    if not _dlsconfig.exists():
                        console.print(
                            f"\n[bold red]❌ Configuration error:[/bold red] "
                            f".potpieallowed.json enables '*.dml' parsing but "
                            f"[cyan]dlsconfig.json[/cyan] is missing from the repo root.\n\n"
                            f"[yellow]How to fix:[/yellow]\n"
                            f"  • Add [cyan]{_dlsconfig}[/cyan] listing the DML devices to index\n"
                            f"    (see [dim]docs/scip_dml_design.md[/dim] for the format), or\n"
                            f"  • Remove [cyan]'*.dml'[/cyan] from the 'language' list in "
                            f"[cyan].potpieallowed.json[/cyan] to skip DML parsing."
                        )
                        raise SystemExit(1)
            except (SystemExit, KeyboardInterrupt):
                raise
            except Exception:
                pass  # malformed .potpieallowed.json — let downstream handle it

        console.print(Panel.fit(
            f"[bold cyan]Repository:[/bold cyan] {repo_name}\n"
            f"[bold cyan]Path:[/bold cyan] {repo_path}\n"
            f"[bold cyan]Branch:[/bold cyan] {branch}\n"
            f"[bold cyan]Commit:[/bold cyan] {commit_id[:12] if commit_id else 'unknown'}\n"
            f"[bold cyan]Cleanup:[/bold cyan] {'Yes' if cleanup else 'No'}\n"
            f"{lr_line}",
            title="🔨 Parsing Configuration",
            border_style="cyan"
        ))

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            # Step 1: Register project
            task1 = progress.add_task("📝 Registering project...", total=None)

            project_id = await runtime.projects.register(
                repo_name=repo_name,
                branch_name=branch,
                user_id=user_id,
                repo_path=repo_path,
                commit_id=commit_id,
            )

            progress.update(task1, completed=True)
            console.print(f"✅ Project registered: [cyan]{project_id}[/cyan]")

            # Step 2: Parse repository
            task2 = progress.add_task(
                "🔨 Building knowledge graph (this may take several minutes)...",
                total=None
            )

            result = await runtime.parsing.parse_project(
                project_id=project_id,
                user_id=user_id,
                user_email=f"{user_id}@cli.local",
                cleanup_graph=cleanup,
                commit_id=commit_id,
                force=force,
                lightrag_ingest=lightrag_ingest,
            )

            progress.update(task2, completed=True)

        if result.success:
            # Get statistics
            node_count = await runtime.parsing.get_node_count(project_id)

            console.print("\n[bold green]✅ Parsing completed successfully![/bold green]\n")

            # Display results
            table = Table(title="📊 Parsing Results", show_header=True, header_style="bold magenta")
            table.add_column("Metric", style="cyan", width=20)
            table.add_column("Value", style="green")

            table.add_row("Project ID", project_id)
            table.add_row("Repository", repo_name)
            table.add_row("Branch", branch)
            table.add_row("Path", repo_path)
            table.add_row("Nodes Created", str(node_count))
            table.add_row("Status", "READY")

            console.print(table)

            # Save to config for quick access
            _save_last_project(project_id, repo_name)

            console.print(f"\n💡 [yellow]Quick start commands:[/yellow]")
            console.print(f"   [dim]# Interactive chat[/dim]")
            console.print(f"   potpie-cli chat -p {project_id}")
            console.print(f"   [dim]# Or use the shortcut (uses last parsed project)[/dim]")
            console.print(f"   potpie-cli chat")
            console.print(f"   [dim]# One-shot question[/dim]")
            console.print(f"   potpie-cli ask \"Explain the architecture\" -p {project_id}")
            console.print(f"   [dim]# LightRAG query[/dim]")
            console.print(f"   potpie-cli lightrag query -p {project_id} -q \"...\"")

        else:
            console.print(f"[bold red]❌ Parsing failed:[/bold red] {result.error_message}")
            raise click.Abort()

    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@parse.command(name="status")
@click.argument('project_id', required=False)
def parse_status(project_id: Optional[str]):
    """
    Check parsing status for a project.

    If no project ID provided, shows status of last parsed project.
    """
    asyncio.run(_parse_status(project_id))


async def _parse_status(project_id: Optional[str]):
    """Check parsing status."""
    try:
        if not project_id:
            project_id = _get_last_project()
            if not project_id:
                console.print("[yellow]No project ID provided and no recent project found.[/yellow]")
                console.print("Usage: potpie-cli parse status <project-id>")
                raise click.Abort()

        runtime = await ctx_obj.get_runtime()

        with console.status("[bold cyan]Checking status...", spinner="dots"):
            status = await runtime.parsing.get_status(project_id)
            node_count = await runtime.parsing.get_node_count(project_id)

        # Status indicator
        status_emoji = {
            "READY": "✅",
            "SUBMITTED": "⏳",
            "ERROR": "❌",
            "PENDING": "🕐"
        }.get(status.value, "❓")

        table = Table(title=f"Project Status", show_header=True, header_style="bold cyan")
        table.add_column("Property", style="cyan", width=20)
        table.add_column("Value", style="green")

        table.add_row("Project ID", project_id)
        table.add_row("Status", f"{status_emoji} {status.value}")
        table.add_row("Nodes in Graph", str(node_count))
        table.add_row("Ready for Queries", "✅ Yes" if status == ProjectStatus.READY else "❌ No")

        console.print(table)

        if status != ProjectStatus.READY:
            console.print(f"\n[yellow]💡 Project is not ready yet. Current status: {status.value}[/yellow]")

    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@cli.group()
def lightrag():
    """LightRAG: export Neo4j graph to local stores and query it."""
    pass


@lightrag.command("ingest")
@click.argument("project_id", required=False)
@click.option(
    "--project",
    "-p",
    "project_option",
    default=None,
    help="Project ID (avoids LIGHTRAG_PROJECT_ID in .env). Positional PROJECT_ID overrides this.",
)
@click.option(
    "--user-id",
    "-u",
    default=None,
    help="User ID for LightRAG workspace path (default: CLI default user)",
)
def lightrag_ingest_cmd(
    project_id: Optional[str],
    project_option: Optional[str],
    user_id: Optional[str],
):
    """
    Export an existing Neo4j code graph into LightRAG (ainsert_custom_kg).

    Reads NODE rows with non-empty docstring and relationships among them.
    Writes JsonKV + NanoVectorDB + NetworkX under LIGHTRAG_WORKING_DIR.
    Does not run parsing or inference; use after a project already has docstrings in Neo4j.

    Project ID: positional argument, then ``-p`` / ``--project``, then LIGHTRAG_PROJECT_ID (.env),
    then the last project from parse repo (~/.potpie/config.yaml). To list IDs:
    potpie-cli projects list

    Examples:

        potpie-cli lightrag ingest -p <project-id>

        potpie-cli lightrag ingest

        potpie-cli lightrag ingest <project-id>

        potpie-cli lightrag ingest -u myuser -p <project-id>
    """
    resolved = project_id or project_option
    asyncio.run(_parse_lightrag_ingest(resolved, user_id))


async def _parse_lightrag_ingest(
    project_id: Optional[str],
    user_id: Optional[str],
) -> None:
    from app.core.config_provider import config_provider
    from app.modules.parsing.lightrag_sync import LightRAGIngestService

    uid = user_id or ctx_obj.default_user_id

    try:
        project_id = _resolve_lightrag_project_id_cli(project_id)

        neo4j_config = config_provider.get_neo4j_config()
        if not neo4j_config.get("uri"):
            console.print("[red]NEO4J_URI is not configured.[/red]")
            raise click.Abort()

        console.print(
            Panel.fit(
                f"[bold cyan]Project ID:[/bold cyan] {project_id}\n"
                f"[bold cyan]User ID:[/bold cyan] {uid}\n"
                f"[bold cyan]Working dir:[/bold cyan] {config_provider.get_lightrag_working_dir()}",
                title="LightRAG ingest",
                border_style="cyan",
            )
        )

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("Exporting Neo4j → LightRAG...", total=None)
            svc = LightRAGIngestService.from_config(neo4j_config)
            result = await svc.ingest_project(str(project_id), str(uid))
            progress.update(task, completed=True)

        if result.get("status") == "skipped":
            console.print(
                f"[yellow]Skipped:[/yellow] {result.get('reason', 'no_docstring_nodes')} "
                f"(no NODE rows with docstring for repoId={project_id})."
            )
            return

        table = Table(title="LightRAG ingest", show_header=True, header_style="bold magenta")
        table.add_column("Field", style="cyan", width=18)
        table.add_column("Value", style="green")
        for key in ("status", "workspace", "chunks", "entities", "relationships"):
            if key in result:
                table.add_row(key, str(result[key]))
        console.print(table)
        console.print("[bold green]Done.[/bold green]")

    except click.Abort:
        raise
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@lightrag.command("query")
@click.option(
    "--query",
    "-q",
    "question",
    required=True,
    help="Natural-language question about the code (docstring-based graph)",
)
@click.option(
    "--mode",
    type=click.Choice(
        ["local", "global", "hybrid", "mix", "naive", "bypass"],
        case_sensitive=False,
    ),
    default="hybrid",
    help="LightRAG retrieval mode (default: hybrid)",
)
@click.option(
    "--context-only",
    is_flag=True,
    help="Return retrieved context only (no LLM answer synthesis)",
)
@click.option(
    "--user-id",
    "-u",
    default=None,
    help="User ID for workspace path (must match lightrag ingest; default: CLI user)",
)
@click.option(
    "--project",
    "-p",
    "project_id",
    default=None,
    help="Project ID (avoids LIGHTRAG_PROJECT_ID in .env); default: env or last parsed project",
)
def lightrag_query_cmd(
    question: str,
    mode: str,
    context_only: bool,
    user_id: Optional[str],
    project_id: Optional[str],
):
    """
    Query the code graph via LightRAG (run ``lightrag ingest`` first).

    Uses LIGHTRAG_WORKING_DIR and the same user/project workspace as ingest.
    LLM: LIGHTRAG_QUERY_MODEL or CHAT_MODEL / INFERENCE_MODEL (LiteLLM).

    Project ID: ``-p`` / ``--project``, or LIGHTRAG_PROJECT_ID (.env), or last parsed project.

    Examples:

        potpie-cli lightrag query -p <project-id> -q "How does parsing_service work?"

        potpie-cli lightrag query -q "Overall architecture?" --mode global
    """
    asyncio.run(_parse_lightrag_query(question, mode, context_only, user_id, project_id))


async def _parse_lightrag_query(
    question: str,
    mode: str,
    context_only: bool,
    user_id: Optional[str],
    project_id: Optional[str],
) -> None:
    from app.core.config_provider import config_provider
    from app.modules.parsing.lightrag_sync import LightRAGQueryService

    uid = user_id or ctx_obj.default_user_id
    try:
        pid = _resolve_lightrag_project_id_cli(project_id)
        console.print(
            Panel.fit(
                f"[bold cyan]Project:[/bold cyan] {pid}\n"
                f"[bold cyan]User:[/bold cyan] {uid}\n"
                f"[bold cyan]Mode:[/bold cyan] {mode}\n"
                f"[bold cyan]Model:[/bold cyan] {config_provider.get_lightrag_query_model()}",
                title="LightRAG query",
                border_style="cyan",
            )
        )
        svc = LightRAGQueryService()
        with console.status("[bold cyan]Querying LightRAG...", spinner="dots"):
            answer = await svc.query(
                question,
                user_id=str(uid),
                project_id=str(pid),
                mode=mode.lower(),  # type: ignore[arg-type]
                only_need_context=context_only,
            )
        console.print(Markdown(answer) if answer.strip() else "[dim](empty response)[/dim]")
    except click.Abort:
        raise
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@cli.group("graph-rag")
def graph_rag():
    """Neo4j-native graph RAG (no on-disk LightRAG; uses docstring vector index)."""
    pass


@graph_rag.command("query")
@click.option(
    "--query",
    "-q",
    "question",
    required=True,
    help="Natural-language question about the codebase",
)
@click.option(
    "--mode",
    type=click.Choice(
        ["naive", "local", "global", "hybrid"],
        case_sensitive=False,
    ),
    default="hybrid",
    help="Retrieval mode (default: hybrid)",
)
@click.option(
    "--context-only",
    is_flag=True,
    help="Print retrieved context only (no answer LLM)",
)
@click.option(
    "--user-id",
    "-u",
    default=None,
    help="User id for project lookup (default: CLI user)",
)
@click.option(
    "--project",
    "-p",
    "project_id",
    default=None,
    help="Project ID; default from LIGHTRAG_PROJECT_ID or last parsed project",
)
def graph_rag_query_cmd(
    question: str,
    mode: str,
    context_only: bool,
    user_id: Optional[str],
    project_id: Optional[str],
):
    """
    Query via Neo4j graph + embeddings (compare with ``lightrag query``).

    Requires parsed graph and completed inference (vector index on NODE).

    Examples:

        potpie-cli graph-rag query -p <id> -q "How does parsing work?"

        potpie-cli graph-rag query -q "Architecture overview?" --mode global
    """
    asyncio.run(_graph_rag_query(question, mode, context_only, user_id, project_id))


async def _graph_rag_query(
    question: str,
    mode: str,
    context_only: bool,
    user_id: Optional[str],
    project_id: Optional[str],
) -> None:
    import app.core.models  # noqa: F401 — register ORM mappers (Project ↔ User, etc.)

    from app.core.config_provider import config_provider
    from app.core.database import SessionLocal
    from app.modules.parsing.knowledge_graph.neo4j_graph_rag import Neo4jGraphRagService
    from app.modules.projects.projects_service import ProjectService

    uid = user_id or ctx_obj.default_user_id
    db = SessionLocal()
    try:
        raw_pid = project_id
        if not raw_pid:
            raw_pid = config_provider.get_lightrag_project_id()
        if not raw_pid:
            raw_pid = _get_last_project()
        if not raw_pid:
            console.print(
                "[yellow]No project ID: use -p, set LIGHTRAG_PROJECT_ID, or parse a repo first.[/yellow]"
            )
            raise click.Abort()
        proj = await ProjectService(db).get_project_repo_details_from_db(raw_pid, uid)
        if not proj:
            console.print(f"[red]Project not found for user: {raw_pid}[/red]")
            raise click.Abort()
        pid = str(proj["id"])
        console.print(
            Panel.fit(
                f"[bold cyan]Project:[/bold cyan] {pid}\n"
                f"[bold cyan]User:[/bold cyan] {uid}\n"
                f"[bold cyan]Mode:[/bold cyan] {mode}\n"
                f"[bold cyan]Model:[/bold cyan] {config_provider.get_graph_rag_query_model()}",
                title="Neo4j graph RAG",
                border_style="cyan",
            )
        )
        svc = Neo4jGraphRagService(db, uid)
        try:
            with console.status("[bold cyan]Running graph RAG...", spinner="dots"):
                answer = await svc.query(
                    question,
                    project_id=pid,
                    mode=mode.lower(),  # type: ignore[arg-type]
                    only_need_context=context_only,
                )
        finally:
            svc.close()
        console.print(Markdown(answer) if answer.strip() else "[dim](empty response)[/dim]")
    except click.Abort:
        raise
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()
    finally:
        db.close()


# ============================================================================
# AGENT COMMANDS (Chat & Q&A)
# ============================================================================

@cli.command()
@click.option('--project', '-p', help='Project ID to chat about')
@click.option('--agent', '-a', default='codebase_qna_agent',
              help='Agent to use (default: codebase_qna_agent)')
def chat(project: Optional[str], agent: str):
    """
    🗣️  Start an interactive chat session with an agent.

    Examples:
        potpie-cli chat                                    # Use last project
        potpie-cli chat -p <project-id>                   # Specify project
        potpie-cli chat -p <id> -a code_generation_agent  # Use code gen agent
        potpie-cli chat -a debugging_agent                # Debug last project
    """
    asyncio.run(_chat(project, agent))


async def _chat(project_id: Optional[str], agent_id: str):
    """Interactive chat implementation."""
    try:
        if not project_id:
            project_id = _get_last_project()
            if not project_id:
                console.print("[yellow]No project specified and no recent project found.[/yellow]")
                console.print("Usage: potpie-cli chat --project <project-id>")
                console.print("Or parse a repository first: potpie-cli parse repo /path/to/repo")
                raise click.Abort()

        runtime = await ctx_obj.get_runtime()

        # Get agent handle
        try:
            agent = getattr(runtime.agents, agent_id)
        except AttributeError:
            console.print(f"[red]Agent '{agent_id}' not found.[/red]")
            console.print("Run 'potpie-cli agents' to see available agents.")
            raise click.Abort()

        # Get project info
        project_info = await runtime.projects.get(project_id)

        # Display header
        console.print(Panel.fit(
            f"[bold cyan]Agent:[/bold cyan] {agent_id}\n"
            f"[bold cyan]Project:[/bold cyan] {project_info.repo_name}\n"
            f"[bold cyan]Branch:[/bold cyan] {project_info.branch_name}\n"
            f"[bold cyan]Project ID:[/bold cyan] {project_id}\n\n"
            f"[dim]Type 'exit', 'quit', or 'q' to end the session[/dim]",
            title="🤖 Potpie Chat Session",
            border_style="cyan"
        ))

        history = []
        MAX_HISTORY_TURNS = 5  # Keep only last 5 conversation turns to avoid token limit

        while True:
            try:
                query = console.input("\n[bold blue]You:[/bold blue] ")
            except (KeyboardInterrupt, EOFError):
                console.print("\n[yellow]Goodbye! 👋[/yellow]")
                break

            if query.lower().strip() in ["exit", "quit", "q"]:
                console.print("[yellow]Goodbye! 👋[/yellow]")
                break

            if not query.strip():
                continue

            # Create context
            ctx = ChatContext(
                project_id=project_id,
                project_name=project_info.repo_name,
                curr_agent_id=agent_id,
                query=query,
                history=history,
                user_id=ctx_obj.default_user_id
            )

            console.print("[bold green]🤖 Agent:[/bold green] ", end="")

            response_text = ""
            try:
                async for chunk in agent.stream(ctx):
                    console.print(chunk.response, end="", markup=False)
                    response_text += chunk.response

                console.print()  # New line after response

                # Update history (keep only recent turns to avoid token limit)
                history.append({"role": "user", "content": query})
                history.append({"role": "assistant", "content": response_text})

                # Trim history to prevent token overflow
                if len(history) > MAX_HISTORY_TURNS * 2:  # Each turn = 2 messages
                    history = history[-MAX_HISTORY_TURNS * 2:]

            except Exception as e:
                console.print(f"\n[red]Error during agent execution: {e}[/red]")

    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@cli.command()
@click.argument('query')
@click.option('--project', '-p', help='Project ID')
@click.option('--agent', '-a', default='codebase_qna_agent', help='Agent to use')
@click.option('--markdown/--no-markdown', default=True, help='Render as markdown')
@click.option('--json', 'output_json', is_flag=True, help='Output in JSON format with answer and source files')
def ask(query: str, project: Optional[str], agent: str, markdown: bool, output_json: bool):
    """
    ❓ Ask a one-shot question to an agent.

    Examples:
        potpie-cli ask "How does authentication work?"
        potpie-cli ask "Explain the main function" -p <project-id>
        potpie-cli ask "Find all API endpoints" -a codebase_qna_agent
        potpie-cli ask "How does auth work?" --json
    """
    asyncio.run(_ask(query, project, agent, markdown, output_json))


async def _ask(query: str, project_id: Optional[str], agent_id: str, render_markdown: bool, output_json: bool = False):
    """One-shot question implementation."""
    try:
        if not project_id:
            project_id = _get_last_project()
            if not project_id:
                if output_json:
                    print(json.dumps({"error": "No project specified. Use --project <id> or parse a repo first."}))
                else:
                    console.print("[yellow]No project specified. Use --project <id> or parse a repo first.[/yellow]")
                raise click.Abort()

        runtime = await ctx_obj.get_runtime()

        # Get agent
        try:
            agent = getattr(runtime.agents, agent_id)
        except AttributeError:
            if output_json:
                print(json.dumps({"error": f"Agent '{agent_id}' not found."}))
            else:
                console.print(f"[red]Agent '{agent_id}' not found.[/red]")
            raise click.Abort()

        # Get project info
        project_info = await runtime.projects.get(project_id)

        if not output_json:
            console.print(f"\n[bold cyan]Question:[/bold cyan] {query}")
            console.print(f"[dim]Project: {project_info.repo_name} | Agent: {agent_id}[/dim]\n")

        # Create context (one conversation_id per ask for tracing / future resume flags)
        ctx = ChatContext(
            project_id=project_id,
            project_name=project_info.repo_name,
            curr_agent_id=agent_id,
            query=f"[Codebase: {project_info.repo_name}, project_id: {project_id}] {query}",
            history=[],
            user_id=ctx_obj.default_user_id,
            conversation_id=str(uuid.uuid4()),
        )

        if not output_json:
            with console.status("[bold cyan]Agent is thinking...", spinner="dots"):
                response = await agent.query(ctx)
        else:
            response = await agent.query(ctx)

        if output_json:
            # Build JSON output with answer and source files
            import json
            result = {
                "answer": response.response,
                "sources": []
            }

            # Extract source files from tool calls
            for tool_call in response.tool_calls:
                if tool_call.event_type.value == "result":
                    tool_details = tool_call.tool_call_details
                    # Check if this is a code search or file retrieval / graph tool
                    if tool_call.tool_name in [
                        # Legacy / older tool names (kept for compatibility)
                        "search_code",
                        "get_code",
                        "get_node_from_code",
                        "get_node_from_node_id",
                        # Current repo tool names
                        "fetch_file",
                        "fetch_files_batch",
                        "get_code_from_node_id",
                        "get_code_from_multiple_node_ids",
                        "get_code_from_probable_node_name",
                        "get_code_file_structure",
                        "ask_knowledge_graph_queries",
                        "neo4j_graph_rag_query",
                    ]:
                        # Extract file path and content from tool response
                        file_info = {
                            "tool": tool_call.tool_name,
                            "content": tool_call.tool_response
                        }
                        # Try to extract file path from tool_call_details
                        if "file_path" in tool_details:
                            file_info["file"] = tool_details["file_path"]
                        elif "node_id" in tool_details:
                            file_info["node_id"] = tool_details["node_id"]

                        result["sources"].append(file_info)

            # Also include citations
            if response.citations:
                result["citations"] = response.citations

            print(json.dumps(result, indent=2))
        else:
            console.print("[bold green]🤖 Answer:[/bold green]\n")

            if render_markdown:
                md = Markdown(response.response)
                console.print(md)
            else:
                console.print(response.response)

            console.print()

    except Exception as e:
        if output_json:
            import json
            print(json.dumps({"error": str(e)}))
        else:
            console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@cli.command()
@click.argument('description')
@click.option('--project', '-p', help='Project ID')
@click.option('--preview', is_flag=True, help='Preview changes without applying')
def code(description: str, project: Optional[str], preview: bool):
    """
    💻 Generate code changes using the code generation agent.

    Examples:
        potpie-cli code "Add error handling to user service"
        potpie-cli code "Create a new API endpoint for users" -p <id>
        potpie-cli code "Refactor authentication module" --preview
    """
    asyncio.run(_code(description, project, preview))


async def _code(description: str, project_id: Optional[str], preview: bool):
    """Code generation implementation."""
    try:
        if not project_id:
            project_id = _get_last_project()
            if not project_id:
                console.print("[yellow]No project specified.[/yellow]")
                raise click.Abort()

        runtime = await ctx_obj.get_runtime()
        agent = runtime.agents.code_generation_agent
        project_info = await runtime.projects.get(project_id)

        console.print(f"\n[bold cyan]Task:[/bold cyan] {description}")
        console.print(f"[dim]Project: {project_info.repo_name}[/dim]\n")

        ctx = ChatContext(
            project_id=project_id,
            project_name=project_info.repo_name,
            curr_agent_id=agent.id,
            query=description,
            history=[],
            user_id=ctx_obj.default_user_id
        )

        console.print("[bold green]🤖 Code Agent:[/bold green]\n")

        async for chunk in agent.stream(ctx):
            console.print(chunk.response, end="", markup=False)

        console.print("\n")

        if preview:
            console.print("[yellow]Preview mode - no changes applied[/yellow]")

    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@cli.command()
@click.option('--repo-name', '-r', required=True,
              help='Repository name (as registered in potpie)')
@click.option('--branch', '-b', default='main', show_default=True,
              help='Branch name')
@click.option('--output-dir', '-o', default=None,
              help='Output directory for wiki pages (default: <repo_path>/.repowiki)')
@click.option('--skills-dir', default='.kiro/skills', show_default=True,
              help='Directory containing skill definitions')
@click.option('--timeout', '-t', default=1200, show_default=True, type=int,
              help='Timeout in seconds for the skill script executor')
@click.option('--verbose', '-v', is_flag=True, default=False,
              help='Show debug logging')
def wiki(repo_name: str, branch: str, output_dir: Optional[str],
         skills_dir: str, timeout: int, verbose: bool):
    """
    📖 Generate wiki documentation for a repository using the repowiki skill.

    Examples:
        potpie-cli wiki -r device-modeling-language -b main
        potpie-cli wiki -r myrepo -b develop -o docs/wiki
        potpie-cli wiki -r myrepo --timeout 1800
    """
    asyncio.run(_wiki(repo_name, branch, output_dir, skills_dir, timeout, verbose))


async def _wiki(repo_name: str, branch: str, output_dir: Optional[str],
                skills_dir: str, timeout: int, verbose: bool):
    """Wiki generation via repowiki skill — mirrors _eval pattern."""
    import os
    from pydantic_ai import Agent, RunContext
    from pydantic_ai_skills import SkillsToolset
    from pydantic_ai_skills.directory import SkillsDirectory
    from pydantic_ai_skills.local import LocalSkillScriptExecutor

    def dbg(msg):
        if verbose:
            console.print(f"[dim]{msg}[/dim]")

    # Resolve project
    runtime = await ctx_obj.get_runtime()
    projects = await runtime.projects.list(user_id=ctx_obj.default_user_id)
    matches = [p for p in projects if p.repo_name == repo_name and p.branch_name == branch]
    if not matches:
        console.print(f"[bold red]Error:[/bold red] No project found for repo='{repo_name}' branch='{branch}'.")
        all_branches = [p.branch_name for p in projects if p.repo_name == repo_name]
        if all_branches:
            console.print(f"[yellow]Available branches for '{repo_name}': {all_branches}[/yellow]")
        raise click.Abort()

    project = matches[0]
    repo_path = project.repo_path

    if not repo_path:
        try:
            repo_path = await runtime.repositories.get_path(
                repo_name, ctx_obj.default_user_id, branch=branch
            )
        except Exception:
            repo_path = None

    if not repo_path:
        candidate = Path(repo_name)
        if candidate.exists():
            repo_path = str(candidate.absolute())

    if not repo_path:
        console.print(f"[bold red]Error:[/bold red] Could not resolve local path for repo='{repo_name}' branch='{branch}'.")
        raise click.Abort()

    if output_dir is None:
        output_dir = str(Path(repo_path) / ".repowiki")
    else:
        output_dir = str(Path(output_dir).expanduser().resolve())

    skills_path = Path(skills_dir)
    if not skills_path.is_absolute():
        skills_path = Path(__file__).parent / skills_path

    console.print(Panel.fit(
        f"[bold cyan]Repository:[/bold cyan] {repo_name}\n"
        f"[bold cyan]Branch:[/bold cyan] {branch}\n"
        f"[bold cyan]Project ID:[/bold cyan] {project.id}\n"
        f"[bold cyan]Path:[/bold cyan] {repo_path}\n"
        f"[bold cyan]Output:[/bold cyan] {output_dir}",
        title="📖 Wiki Generation",
        border_style="cyan"
    ))

    user_prompt = (
        f"Generate wiki documentation for the repository.\n"
        f"Use the repowiki skill's generate_wiki script with these args:\n"
        f"  project_id: '{project.id}'\n"
        f"  repo_path: '{repo_path}'\n"
        f"  output_dir: '{output_dir}'\n"
        f"\nIMPORTANT: run_skill_script takes args as a dict, not a list."
        f" Use: skill_name='repowiki', script_name='scripts/generate_wiki.py',"
        f" args={{'project_id': '{project.id}', 'repo_path': '{repo_path}', 'output_dir': '{output_dir}'}}"
    )

    model_name = os.environ.get("CHAT_MODEL", "github_copilot/gpt-4o")
    model = _make_model(model_name)

    if verbose:
        executor = StreamingLocalSkillScriptExecutor(
            callback=_verbose_skill_stream_callback(),
            timeout=timeout,
        )
    else:
        executor = LocalSkillScriptExecutor(timeout=timeout)
    skills_dir_obj = SkillsDirectory(path=str(skills_path), script_executor=executor)
    skills_toolset = SkillsToolset(directories=[skills_dir_obj])

    agent = Agent(
        model=model,
        instructions="You are a technical documentation expert.",
        toolsets=[skills_toolset],
    )

    @agent.instructions
    async def add_skills(ctx: RunContext) -> str | None:
        return await skills_toolset.get_instructions(ctx)

    console.print(f"\n[bold cyan]📖 Running wiki generation via repowiki skill[/bold cyan]\n")
    dbg(f"Prompt: {user_prompt}")

    async with agent.iter(user_prompt) as agent_run:
        dbg("Agent started, iterating nodes...")
        async for node in agent_run:
            dbg(f"Node: {type(node).__name__}")
            if Agent.is_call_tools_node(node):
                for part in node.model_response.parts:
                    if hasattr(part, "tool_name"):
                        console.print(f"\n[dim cyan]🔧 {part.tool_name}[/dim cyan]")
                        if verbose and hasattr(part, "args"):
                            dbg(f"  args: {part.args}")
            elif Agent.is_end_node(node):
                console.print(f"\n[bold green]✅ Done:[/bold green]\n")
                console.print(Markdown(str(node.data.output)))


@cli.command()
@click.option('--repo', '-r', required=True, type=click.Path(exists=True),
              help='Path to repository to generate wiki for')
@click.option('--project', '-p', default=None, help='Project ID (if already parsed; auto-parses when omitted)')
@click.option('--concise', is_flag=True, help='Generate concise wiki (4-6 pages instead of 8-12)')
@click.option('--readme', type=str, default=None, help='Path to README.md relative to repository root (e.g., "README.md")')
@click.option('--skills-dir', default='.kiro/skills', show_default=True,
              help='Directory containing skill definitions')
@click.option('--timeout', '-t', default=1800, show_default=True, type=int,
              help='Timeout in seconds for the skill script executor')
@click.option('--verbose', '-v', is_flag=True, default=False,
              help='Show debug logging (node types, tool args, live script output)')
def deepwiki_open_wiki(repo: str, project: Optional[str], concise: bool, readme: Optional[str],
                       skills_dir: str, timeout: int, verbose: bool):
    """
    📚 Generate comprehensive wiki using deepwiki-open methodology.

    Uses the deepwiki-open-wiki skill and DeepWikiOpenAgent to generate structured
    wiki documentation following the deepwiki-open workflow: analyze structure,
    plan pages, generate content.  Output is written to <repo>/.repowiki/en/content/.

    Examples:
        potpie-cli deepwiki-open-wiki --repo /path/to/repo
        potpie-cli deepwiki-open-wiki -r . -p <project-id>
        potpie-cli deepwiki-open-wiki -r ~/myproject --concise
        potpie-cli deepwiki-open-wiki -r . --readme README.md --verbose
    """
    asyncio.run(_deepwiki_open_wiki(repo, project, concise, readme, skills_dir, timeout, verbose))


async def _deepwiki_open_wiki(
    repo_path: str,
    project_id: Optional[str],
    concise: bool,
    readme_path: Optional[str],
    skills_dir: str,
    timeout: int,
    verbose: bool,
):
    """DeepWiki Open wiki generation via the deepwiki-open-wiki skill."""
    import os
    from pydantic_ai import Agent, RunContext
    from pydantic_ai_skills import SkillsToolset
    from pydantic_ai_skills.directory import SkillsDirectory

    def dbg(msg):
        if verbose:
            console.print(f"[dim]{msg}[/dim]")

    repo_path = str(Path(repo_path).expanduser().resolve())
    repo_name = Path(repo_path).name

    skills_path = Path(skills_dir)
    if not skills_path.is_absolute():
        skills_path = Path(__file__).parent / skills_path

    # Build args dict for the skill script
    args_dict: dict = {"repo_path": repo_path}
    if project_id:
        args_dict["project_id"] = project_id
    if concise:
        args_dict["concise"] = True
    if readme_path:
        args_dict["readme"] = readme_path

    user_prompt = (
        f"Generate {'concise' if concise else 'comprehensive'} wiki documentation "
        f"for the repository '{repo_name}'.\n"
        f"Use the deepwiki-open-wiki skill's generate_deepwiki script.\n"
        f"IMPORTANT: run_skill_script takes args as a dict, not a list.\n"
        f"Use: skill_name='deepwiki-open-wiki', "
        f"script_name='scripts/generate_deepwiki.py', "
        f"args={args_dict}"
    )

    output_dir = str(Path(repo_path) / ".repowiki" / "en" / "content")

    console.print(Panel.fit(
        f"[bold cyan]Repository:[/bold cyan]  {repo_name}\n"
        f"[bold cyan]Path:[/bold cyan]        {repo_path}\n"
        f"[bold cyan]Project ID:[/bold cyan]  {project_id or '(auto-detect)'}\n"
        f"[bold cyan]Mode:[/bold cyan]        {'Concise (4-6 pages)' if concise else 'Comprehensive (8-12 pages)'}\n"
        f"[bold cyan]README:[/bold cyan]      {'Provided' if readme_path else 'Not provided'}\n"
        f"[bold cyan]Output:[/bold cyan]      {output_dir}",
        title="📚 DeepWiki Open Generation",
        border_style="cyan"
    ))

    model_name = os.environ.get("CHAT_MODEL", "github_copilot/gpt-4o")
    model = _make_model(model_name)

    if verbose:
        executor = StreamingLocalSkillScriptExecutor(
            callback=_verbose_skill_stream_callback(),
            timeout=timeout,
        )
    else:
        from pydantic_ai_skills.local import LocalSkillScriptExecutor
        executor = LocalSkillScriptExecutor(timeout=timeout)

    skills_dir_obj = SkillsDirectory(path=str(skills_path), script_executor=executor)
    skills_toolset = SkillsToolset(directories=[skills_dir_obj])

    agent = Agent(
        model=model,
        instructions="You are a technical documentation expert.",
        toolsets=[skills_toolset],
    )

    @agent.instructions
    async def add_skills(ctx: RunContext) -> str | None:
        return await skills_toolset.get_instructions(ctx)

    console.print(f"\n[bold cyan]📚 Running deepwiki-open-wiki skill[/bold cyan]\n")
    dbg(f"Prompt: {user_prompt}")

    async with agent.iter(user_prompt) as agent_run:
        dbg("Agent started, iterating nodes...")
        async for node in agent_run:
            dbg(f"Node: {type(node).__name__}")
            if Agent.is_call_tools_node(node):
                for part in node.model_response.parts:
                    if hasattr(part, "tool_name"):
                        console.print(f"\n[dim cyan]🔧 {part.tool_name}[/dim cyan]")
                        if verbose and hasattr(part, "args"):
                            dbg(f"  args: {part.args}")
            elif Agent.is_end_node(node):
                console.print(f"\n[bold green]✅ Wiki generation complete:[/bold green]\n")
                console.print(Markdown(str(node.data.output)))


# ============================================================================
# SIMICS DEVICE WIKI COMMAND
# ============================================================================

@cli.command(name="device-wiki")
@click.option('--project', '-p', default=None,
              help='Project ID (uses last parsed project when omitted)')
@click.option('--device', '-d', default=None,
              help='Device name hint (informational; the agent finds the DEVICE node in the graph)')
@click.option('--output-dir', '-o', default=None,
              help='Output directory for wiki pages (default: <repo_path>/.repowiki/en/content)')
def device_wiki(project: Optional[str], device: Optional[str], output_dir: Optional[str]):
    """
    📖 Generate wiki documentation for a Simics DML device model.

    Traverses the code knowledge graph for the given project and generates
    structured Markdown wiki pages covering:

    \b
      • Device overview and system architecture
      • Input interfaces (PORT nodes)
      • Output interfaces (CONNECT nodes)
      • Register banks, registers, and bit-fields
      • Event handlers
      • Device features via template implementations
      • Hardware-software interaction workflows
      • Method call graphs and implementation details

    Output is written to <output-dir>/Project Overview/Simics Device <name>/

    \b
    Examples:
        potpie-cli device-wiki -p <project-id>
        potpie-cli device-wiki -p <project-id> -d my_device
        potpie-cli device-wiki -p <project-id> -o /tmp/wiki
    """
    asyncio.run(_device_wiki(project, device, output_dir))


async def _device_wiki(
    project_id: Optional[str],
    device_hint: Optional[str],
    output_dir: Optional[str],
):
    """Invoke SimicsDeviceWikiAgent and stream output to the console."""
    try:
        if not project_id:
            project_id = _get_last_project()
            if not project_id:
                console.print(
                    "[yellow]No project specified. Use --project <id> or parse a repo first.[/yellow]"
                )
                raise click.Abort()

        runtime = await ctx_obj.get_runtime()

        try:
            agent_handle = runtime.agents.simics_device_wiki_agent
        except AttributeError:
            console.print(
                "[bold red]Error:[/bold red] 'simics_device_wiki_agent' not found. "
                "Make sure the backend is up-to-date."
            )
            raise click.Abort()

        project_info = await runtime.projects.get(project_id)
        if project_info is None:
            console.print(f"[bold red]Error:[/bold red] Project '{project_id}' not found.")
            raise click.Abort()

        # Resolve output directory and expose it to _write_wiki_page via env var
        if output_dir:
            wiki_content_dir = str(Path(output_dir).expanduser().resolve())
        elif project_info.repo_path:
            wiki_content_dir = str(
                Path(project_info.repo_path) / ".repowiki" / "en" / "content"
            )
        else:
            wiki_content_dir = str(Path.cwd() / ".repowiki" / "en" / "content")

        os.environ["POTPIE_WIKI_OUTPUT_DIR"] = wiki_content_dir

        device_label = device_hint or "(auto-detect from graph)"
        console.print(Panel.fit(
            f"[bold cyan]Project ID:[/bold cyan]  {project_id}\n"
            f"[bold cyan]Repository:[/bold cyan]  {project_info.repo_name}\n"
            f"[bold cyan]Device:[/bold cyan]      {device_label}\n"
            f"[bold cyan]Output:[/bold cyan]      {wiki_content_dir}",
            title="📖 Simics Device Wiki Generation",
            border_style="cyan",
        ))

        query = (
            f"Generate comprehensive wiki documentation for the Simics DML device model"
            + (f" '{device_hint}'" if device_hint else "")
            + f" in project {project_id}."
        )

        ctx = ChatContext(
            project_id=project_id,
            project_name=project_info.repo_name,
            curr_agent_id="simics_device_wiki_agent",
            query=query,
            history=[],
            user_id=ctx_obj.default_user_id,
        )

        console.print("\n[bold cyan]📖 Device wiki generation started...[/bold cyan]\n")

        async for chunk in agent_handle.stream(ctx):
            if chunk.response:
                console.print(chunk.response, end="", markup=False)

        console.print()

    except click.Abort:
        raise
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@cli.command()
def agents():
    """
    📋 List all available agents and their descriptions.
    """
    asyncio.run(_list_agents())


async def _list_agents():
    """List available agents."""
    try:
        runtime = await ctx_obj.get_runtime()
        agents = runtime.agents.list_agents()

        table = Table(title="🤖 Available Agents", show_header=True, header_style="bold magenta")
        table.add_column("Agent ID", style="cyan", width=30)
        table.add_column("Name", style="green", width=25)
        table.add_column("Description", style="white")

        for agent in agents:
            table.add_row(agent.id, agent.name, agent.description)

        console.print(table)

        console.print(f"\n💡 [yellow]Usage:[/yellow]")
        console.print(f"   potpie-cli chat --agent <agent-id>")
        console.print(f"   potpie-cli ask \"question\" --agent <agent-id>")

    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


# ============================================================================
# PROJECT MANAGEMENT COMMANDS
# ============================================================================

@cli.group()
def projects():
    """Manage projects in Postgres (list IDs, remove). Use list to pick a project ID."""
    pass


@projects.command(name="list")
@click.option(
    "--user-id",
    "-u",
    default=None,
    help="User ID (default: CLI default user, same as parse repo)",
)
@click.option(
    "--json",
    "output_json",
    is_flag=True,
    default=False,
    help="Print a JSON array of projects (includes is_last_used)",
)
def list_projects_cmd(user_id: Optional[str], output_json: bool):
    """
    List registered projects and their IDs (for chat, lightrag ingest, etc.).

    Rows marked * match the last project saved by parse repo (~/.potpie/config.yaml).
    """
    asyncio.run(_list_projects(user_id or ctx_obj.default_user_id, output_json))


async def _list_projects(user_id: str, output_json: bool = False):
    """List all projects for a user."""
    try:
        runtime = await ctx_obj.get_runtime(enable_logfire=not output_json)
        with console.status("[bold cyan]Loading projects...", spinner="dots"):
            project_rows = await runtime.projects.list(user_id=user_id)

        last_id = _get_last_project()

        if output_json:
            print(
                json.dumps(
                    [
                        {
                            "id": p.id,
                            "repo_name": p.repo_name,
                            "branch_name": p.branch_name,
                            "status": p.status.value,
                            "repo_path": getattr(p, "repo_path", ""),
                            "is_last_used": bool(last_id and p.id == last_id),
                        }
                        for p in project_rows
                    ],
                    indent=2,
                )
            )
            return

        if not project_rows:
            console.print(
                f"[yellow]No projects found[/yellow] for user [cyan]{user_id}[/cyan]."
            )
            console.print(
                "Parse a repository first: [bold]potpie-cli parse repo /path/to/repo[/bold]"
            )
            return

        table = Table(
            title=f"Registered projects ([cyan]{user_id}[/cyan])",
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("", width=3)
        table.add_column("Project ID", style="green", width=38, no_wrap=True)
        table.add_column("Repository", style="cyan", width=28)
        table.add_column("Branch", style="blue", width=14)
        table.add_column("Repo Path", style="dim")
        table.add_column("Status", style="magenta", width=14)

        status_emoji = {
            "READY": "✅",
            "PARSED": "📊",
            "SUBMITTED": "⏳",
            "ERROR": "❌",
            "INFERRING": "🧠",
            "PROCESSING": "⚙️",
            "CLONED": "📦",
        }

        for project in project_rows:
            sv = (project.status.value or "").upper()
            emoji = status_emoji.get(sv, "❓")
            mark = " * " if last_id and project.id == last_id else ""
            repo_path = getattr(project, "repo_path", "")
            table.add_row(
                mark,
                project.id,
                project.repo_name,
                project.branch_name or "—",
                f"{emoji} {project.status.value}",
                repo_path,
            )

        console.print(table)
        if last_id:
            console.print(
                "[dim]* = last project used by this CLI (~/.potpie/config.yaml). "
                "Use that ID with: potpie-cli lightrag ingest[/dim]"
            )

    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@projects.command(name="remove")
@click.argument('project_id')
@click.option('--force', '-f', is_flag=True, help='Skip confirmation prompt')
def remove_project_cmd(project_id: str, force: bool):
    """
    🗑️  Remove a project and its associated data.

    Examples:
        potpie-cli projects remove <project-id>
        potpie-cli projects remove <project-id> --force
    """
    asyncio.run(_remove_project(project_id, force))


@projects.command(name="remove-all")
@click.option('--user-id', '-u', help='Filter by user ID')
@click.option('--force', '-f', is_flag=True, help='Skip confirmation prompt')
def remove_all_projects_cmd(user_id: Optional[str], force: bool):
    """
    🗑️  Remove all projects and their associated data.

    Examples:
        potpie-cli projects remove-all
        potpie-cli projects remove-all --user-id <user-id>
        potpie-cli projects remove-all --force
    """
    asyncio.run(_remove_all_projects(user_id or ctx_obj.default_user_id, force))


async def _remove_project(project_id: str, force: bool):
    """Remove a project implementation."""
    try:
        runtime = await ctx_obj.get_runtime()

        # Get project info first to display details
        project_info = await runtime.projects.get(project_id)

        if project_info is None:
            console.print(f"[bold red]Error:[/bold red] Project '{project_id}' not found.")
            raise click.Abort()

        # Show what will be deleted
        console.print(Panel.fit(
            f"[bold cyan]Project ID:[/bold cyan] {project_info.id}\n"
            f"[bold cyan]Name:[/bold cyan] {project_info.repo_name}\n"
            f"[bold cyan]Branch:[/bold cyan] {project_info.branch_name}\n"
            f"[bold cyan]Status:[/bold cyan] {project_info.status.value}",
            title="🗑️  Project to Remove",
            border_style="red"
        ))

        # Confirm deletion unless --force is used
        if not force:
            console.print("\n[bold yellow]⚠️  Warning:[/bold yellow] This will delete the project and all associated data from the knowledge graph.")
            confirmation = console.input("[bold red]Are you sure you want to proceed? (yes/no):[/bold red] ")

            if confirmation.lower() not in ['yes', 'y']:
                console.print("[yellow]Deletion cancelled.[/yellow]")
                return

        # Perform deletion
        with console.status("[bold cyan]Deleting project...", spinner="dots"):
            # Clean up all Neo4j nodes/edges for this project first
            from app.modules.parsing.graph_construction.code_graph_service import CodeGraphService
            from app.core.database import get_db

            neo4j_uri = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
            neo4j_user = os.environ.get("NEO4J_USERNAME", "neo4j")
            neo4j_password = os.environ.get("NEO4J_PASSWORD", "")

            code_graph_service = None
            _db_gen = get_db()
            try:
                code_graph_service = CodeGraphService(
                    neo4j_uri, neo4j_user, neo4j_password, next(_db_gen)
                )
                await asyncio.to_thread(code_graph_service.cleanup_graph, project_id)
            except Exception as _cgs_err:
                console.print(f"[yellow]Warning: Neo4j graph cleanup failed: {_cgs_err}[/yellow]")
            finally:
                if code_graph_service is not None:
                    code_graph_service.close()
                # Close the generator so get_db()'s finally block runs and
                # the DB session is properly returned to the connection pool.
                _db_gen.close()

            await runtime.projects.delete(project_id)

        console.print(f"\n[bold green]✅ Project '{project_info.repo_name}' successfully deleted![/bold green]")

        # Clear from config if this was the last used project
        last_project = _get_last_project()
        if last_project == project_id:
            import yaml
            ctx_obj.config_dir.mkdir(exist_ok=True)
            config = {}
            if ctx_obj.config_file.exists():
                with open(ctx_obj.config_file) as f:
                    config = yaml.safe_load(f) or {}
            if 'last_project' in config:
                del config['last_project']
                with open(ctx_obj.config_file, 'w') as f:
                    yaml.dump(config, f)
                console.print("[dim]Cleared from last used project cache.[/dim]")

    except click.Abort:
        raise
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


async def _remove_all_projects(user_id: str, force: bool):
    """Remove all projects by delegating to _remove_project() for each one.

    This ensures the Neo4j cleanup_graph step runs for every project,
    mirroring the single-remove behaviour exactly.
    """
    try:
        runtime = await ctx_obj.get_runtime()

        # Get all projects for the user
        projects = await runtime.projects.list(user_id=user_id)

        if not projects:
            console.print("[yellow]No projects found to remove.[/yellow]")
            return

        # Show what will be deleted
        console.print(f"\n[bold red]Found {len(projects)} project(s) to remove:[/bold red]\n")

        table = Table(show_header=True, header_style="bold cyan", border_style="red")
        table.add_column("Project ID", style="cyan", width=38)
        table.add_column("Name", style="green", width=25)
        table.add_column("Branch", style="blue", width=15)
        table.add_column("Status", style="magenta", width=12)

        for project in projects:
            status_emoji = {
                "READY": "✅",
                "SUBMITTED": "⏳",
                "ERROR": "❌"
            }.get(project.status.value, "❓")

            table.add_row(
                project.id,
                project.repo_name,
                project.branch_name,
                f"{status_emoji} {project.status.value}",
            )

        console.print(table)

        # Confirm deletion unless --force is used
        if not force:
            console.print("\n[bold yellow]⚠️  Warning:[/bold yellow] This will delete ALL projects and their associated data from the knowledge graph.")
            confirmation = console.input(f"[bold red]Type 'DELETE ALL' to confirm removal of {len(projects)} project(s):[/bold red] ")

            if confirmation != 'DELETE ALL':
                console.print("[yellow]Deletion cancelled.[/yellow]")
                return

        # Delegate to _remove_project() with force=True so the Neo4j
        # cleanup_graph step and runtime.projects.delete both run for each project.
        deleted_count = 0
        failed_count = 0

        for project in projects:
            try:
                await _remove_project(project.id, force=True)
                deleted_count += 1
            except Exception as e:
                console.print(f"[bold red]Failed to delete project '{project.repo_name}':[/bold red] {e}")
                failed_count += 1

        # Summary
        console.print(f"\n[bold green]✅ Successfully deleted {deleted_count} project(s)![/bold green]")
        if failed_count > 0:
            console.print(f"[bold red]❌ Failed to delete {failed_count} project(s).[/bold red]")

    except click.Abort:
        raise
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


# ============================================================================
# CACHE COMMANDS
# ============================================================================

@cli.group()
def cache():
    """
    🧹 Inspect or clear Potpie caches (Postgres inference cache, CLI config).

    Examples:
        potpie-cli cache stats
        potpie-cli cache clean --inference-expired
        potpie-cli cache clean --inference-project <project-id> --force
        potpie-cli cache clean --inference-all --force
    """
    pass


@cache.command("stats")
@click.option(
    "--project-id",
    "-p",
    default=None,
    help="Limit entry counts to rows tagged with this project_id (metadata only)",
)
def cache_stats_cmd(project_id: Optional[str]):
    """Show inference cache statistics."""
    asyncio.run(_cache_stats(project_id))


async def _cache_stats(project_id: Optional[str]):
    try:
        runtime = await ctx_obj.get_runtime()
        from app.modules.parsing.services.cache_cleanup_service import CacheCleanupService
        from app.modules.parsing.services.inference_cache_service import InferenceCacheService

        db = runtime.db.get_session()
        try:
            svc = InferenceCacheService(db)
            stats = svc.get_cache_stats(project_id=project_id)
            cleanup = CacheCleanupService(db)
            cstats = cleanup.get_cleanup_stats()
        finally:
            db.close()

        console.print(Panel.fit(
            f"[bold]Inference cache (Postgres)[/bold]\n"
            f"  Total rows: [cyan]{stats['total_entries']}[/cyan]\n"
            f"  Total access events (sum): [cyan]{stats['total_access_count']}[/cyan]\n"
            f"  Avg accesses / row: [cyan]{stats['average_access_count']:.2f}[/cyan]\n"
            f"\n[bold]TTL cleanup (INFERENCE_CACHE_TTL_DAYS={cstats['cache_ttl_days']})[/bold]\n"
            f"  Would expire (older than cutoff): [yellow]{cstats['expired_entries']}[/yellow]\n"
            f"  Cutoff: [dim]{cstats['cutoff_date']}[/dim]",
            title="📊 Cache stats",
            border_style="cyan",
        ))
        if project_id:
            console.print(
                "[dim]Note: lookups are global by content_hash; project_id filters stats only.[/dim]"
            )
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


@cache.command("clean")
@click.option(
    "--inference-all",
    is_flag=True,
    help="Delete all rows in the Postgres inference_cache table",
)
@click.option(
    "--inference-project",
    type=str,
    default=None,
    metavar="PROJECT_ID",
    help="Delete inference_cache rows tagged with this project_id (not global hash matches)",
)
@click.option(
    "--inference-expired",
    is_flag=True,
    help="Delete inference_cache rows older than INFERENCE_CACHE_TTL_DAYS (default 30)",
)
@click.option(
    "--inference-trim",
    is_flag=True,
    help="If row count exceeds --max-entries, delete least-accessed rows",
)
@click.option(
    "--max-entries",
    type=int,
    default=100_000,
    show_default=True,
    help="Retention cap when using --inference-trim",
)
@click.option(
    "--cli-config",
    is_flag=True,
    help="Remove last_project from ~/.potpie/config.yaml",
)
@click.option(
    "--force",
    "-f",
    is_flag=True,
    help="Skip confirmation for destructive inference cache actions",
)
def cache_clean_cmd(
    inference_all: bool,
    inference_project: Optional[str],
    inference_expired: bool,
    inference_trim: bool,
    max_entries: int,
    cli_config: bool,
    force: bool,
):
    """Clear selected caches. Specify at least one flag."""
    asyncio.run(
        _cache_clean(
            inference_all=inference_all,
            inference_project=inference_project,
            inference_expired=inference_expired,
            inference_trim=inference_trim,
            max_entries=max_entries,
            cli_config=cli_config,
            force=force,
        )
    )


async def _cache_clean(
    *,
    inference_all: bool,
    inference_project: Optional[str],
    inference_expired: bool,
    inference_trim: bool,
    max_entries: int,
    cli_config: bool,
    force: bool,
):
    from app.modules.parsing.services.cache_cleanup_service import CacheCleanupService

    has_inference_op = (
        inference_all
        or inference_project is not None
        or inference_expired
        or inference_trim
    )
    if not has_inference_op and not cli_config:
        raise click.UsageError(
            "Specify at least one of: --inference-all, --inference-project, "
            "--inference-expired, --inference-trim, --cli-config"
        )

    if inference_all and inference_project is not None:
        raise click.UsageError("Cannot combine --inference-all with --inference-project")

    destructive = inference_all or inference_project is not None

    try:
        if has_inference_op:
            runtime = await ctx_obj.get_runtime()

            if destructive and not force:
                console.print(
                    "[bold yellow]⚠️  This permanently removes inference cache rows from Postgres.[/bold yellow]"
                )
                confirmation = console.input(
                    "[bold red]Type 'yes' to proceed:[/bold red] "
                )
                if confirmation.lower() not in ("yes", "y"):
                    console.print("[yellow]Cancelled.[/yellow]")
                    return

            db = runtime.db.get_session()
            try:
                cleanup = CacheCleanupService(db)
                if inference_all:
                    n = cleanup.clear_all_entries()
                    console.print(f"[green]Removed {n} inference cache row(s) (full clear).[/green]")
                elif inference_project is not None:
                    n = cleanup.clear_entries_for_project(inference_project)
                    console.print(
                        f"[green]Removed {n} inference cache row(s) for project "
                        f"[cyan]{inference_project}[/cyan].[/green]"
                    )
                if inference_expired and not inference_all:
                    n = cleanup.cleanup_expired_entries()
                    console.print(f"[green]Removed {n} expired inference cache row(s).[/green]")
                if inference_trim and not inference_all:
                    n = cleanup.cleanup_least_accessed(max_entries=max_entries)
                    if n:
                        console.print(
                            f"[green]Trimmed {n} least-accessed inference cache row(s) "
                            f"(cap={max_entries}).[/green]"
                        )
                    else:
                        console.print(
                            "[dim]Inference cache at or below --max-entries; nothing trimmed.[/dim]"
                        )
            finally:
                db.close()

        if cli_config:
            import yaml

            ctx_obj.config_dir.mkdir(exist_ok=True)
            config: dict = {}
            if ctx_obj.config_file.exists():
                with open(ctx_obj.config_file) as f:
                    config = yaml.safe_load(f) or {}
            if config.pop("last_project", None) is not None:
                with open(ctx_obj.config_file, "w") as f:
                    yaml.dump(config, f)
                console.print("[green]Cleared last_project from CLI config.[/green]")
            else:
                console.print("[dim]No last_project entry in CLI config.[/dim]")

    except click.Abort:
        raise
    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise click.Abort()


# ============================================================================
# UTILITY FUNCTIONS
# ============================================================================

def _make_model(model_name: str, available_tools: "list[str] | None" = None):
    """Return the appropriate pydantic-ai Model for *model_name*.

    Model names starting with ``copilot_cli/`` are routed to
    :class:`CopilotModel`; everything else is passed to
    :class:`LiteLLMModel` as-is.

    Args:
        model_name: LLM model name, e.g. ``'copilot_cli/gpt-4.1'``.
        available_tools: Whitelist of Copilot-native tools to enable.
            Pass ``[]`` to disable ALL native tools so the model can only
            use the pydantic-ai toolsets (e.g. ``run_skill_script``).
            ``None`` (default) leaves native tools at their default set.
    """
    _COPILOT_PREFIX = "copilot_cli/"
    if model_name.startswith(_COPILOT_PREFIX):
        from app.modules.intelligence.provider.copilot_model import CopilotModel
        kwargs: dict = {}
        if available_tools is not None:
            kwargs["available_tools"] = available_tools
        return CopilotModel(model_name[len(_COPILOT_PREFIX):], **kwargs)
    from app.modules.intelligence.provider.litellm_model import LiteLLMModel
    return LiteLLMModel(model_name)


def _save_last_project(project_id: str, project_name: str):
    """Save last used project to config."""
    import yaml

    ctx_obj.config_dir.mkdir(exist_ok=True)

    config = {}
    if ctx_obj.config_file.exists():
        with open(ctx_obj.config_file) as f:
            config = yaml.safe_load(f) or {}

    config['last_project'] = {
        'id': project_id,
        'name': project_name
    }

    with open(ctx_obj.config_file, 'w') as f:
        yaml.dump(config, f)


def _get_last_project() -> Optional[str]:
    """Get last used project ID from config."""
    import yaml

    if not ctx_obj.config_file.exists():
        return None

    try:
        with open(ctx_obj.config_file) as f:
            config = yaml.safe_load(f) or {}
        return config.get('last_project', {}).get('id')
    except Exception:
        return None


# ============================================================================
# EVAL-WIKI COMMAND
# ============================================================================

@cli.command(name="eval-wiki")
@click.option("--project", "-p", required=False, default=None,
              help="Project ID whose code graph is used as ground truth")
@click.option("--repo", "-r", default=None,
              help="Repo name to auto-resolve project ID (alternative to --project)")
@click.option("--wiki-dir", "-w", default=None,
              help=(
                  "Path to the wiki docs directory to evaluate. "
                  "Accepts an absolute path, a relative path, or a bare folder name "
                  "resolved against the current working directory. "
                  "Auto-detects .repowiki/en/content/, .codewiki, .deepwiki-open when omitted."
              ))
@click.option("--reference-docs-dir", default=None,
              help=(
                  "Mode A: path to a reference/deepwiki markdown docs directory "
                  "(e.g. exported via `deepwiki-export`). When provided, rubrics are "
                  "generated from these docs via the CodeWikiBench pipeline and used "
                  "directly — AI and graph rubric generation are skipped."
              ))
@click.option("--reference-docs-weight", type=float, default=1.0, show_default=True,
              help="Weight for reference-docs rubrics (Mode A only).")
@click.option("--ai-weight", type=float, default=0.4, show_default=True,
              help="Weight for AI-generated rubrics in merge (Mode B only).")
@click.option("--graph-weight", type=float, default=0.6, show_default=True,
              help="Weight for graph-derived rubrics in merge (Mode B only).")
@click.option("--context-window", type=int, default=None,
              help=(
                  "LLM context window in tokens (default: 120000). Controls wiki-content "
                  "chunk size per LLM call and concurrent batch size. "
                  "Use 128000 for GPT-4o/Claude Sonnet, 256000 for Gemini 1.5 Pro. "
                  "Also settable via WIKI_CONTEXT_WINDOW env var."
              ))
@click.option("--output", "-o", default="wiki_eval_score.md",
              show_default=True,
              help="Output report path (.md or .json; both formats always written).")
@click.option("--model", default=None,
              help="LLM model for scoring (defaults to CHAT_MODEL env var).")
@click.option("--skills-dir", default=".kiro/skills", show_default=True,
              help="Directory containing skill definitions.")
@click.option("--timeout", "-t", default=1800, show_default=True, type=int,
              help="Timeout in seconds for the skill script executor.")
@click.option("--verbose", "-v", is_flag=True, default=False,
              help="Show debug logging from the skill script.")
@click.option("--user-id", default=None,
              help="User ID owning the project (defaults to POTPIE_USER_ID or 'defaultuser').")
def eval_wiki_cmd(
    project: Optional[str],
    repo: Optional[str],
    wiki_dir: Optional[str],
    reference_docs_dir: Optional[str],
    reference_docs_weight: float,
    ai_weight: float,
    graph_weight: float,
    context_window: Optional[int],
    output: str,
    model: Optional[str],
    skills_dir: str,
    timeout: int,
    verbose: bool,
    user_id: Optional[str],
):
    """
    📊 Evaluate wiki documentation quality using the code knowledge graph.

    Invokes the wiki-evaluator skill via a pydantic-ai agent + SkillsToolset.

    Runs in one of two mutually exclusive modes:

    \b
    Mode A  (--reference-docs-dir provided):
      Parse reference docs → generate LLM rubrics → evaluate wiki against them.
      AI and graph rubric steps are skipped.

    \b
    Mode B  (default, no --reference-docs-dir):
      Generate AI rubrics from wiki + graph rubrics from code graph → merge → evaluate.

    \b
    Examples:
        potpie-cli eval-wiki -p <project-id>
        potpie-cli eval-wiki -p <project-id> --wiki-dir .codewiki
        potpie-cli eval-wiki -p <project-id> --wiki-dir /path/to/wiki --output report.md
        potpie-cli eval-wiki --repo myrepo --wiki-dir .codewiki
        potpie-cli eval-wiki -p <id> --reference-docs-dir /path/to/ref-docs
        potpie-cli eval-wiki -p <id> --context-window 256000
        potpie-cli eval-wiki -p <id> --verbose
    """
    asyncio.run(_eval_wiki(
        project, repo, wiki_dir, reference_docs_dir, reference_docs_weight,
        ai_weight, graph_weight, context_window, output, model,
        skills_dir, timeout, verbose, user_id,
    ))


async def _eval_wiki(
    project_id: Optional[str],
    repo: Optional[str],
    wiki_dir: Optional[str],
    reference_docs_dir: Optional[str],
    reference_docs_weight: float,
    ai_weight: float,
    graph_weight: float,
    context_window: Optional[int],
    output: str,
    model: Optional[str],
    skills_dir: str,
    timeout: int,
    verbose: bool,
    user_id: Optional[str],
):
    """
    Wiki evaluation implementation — drives the wiki-evaluator skill via a
    pydantic-ai Agent + SkillsToolset (same pattern as `eval` and `wiki` commands).

    Mode A (reference_docs_dir provided): parse reference docs → LLM rubrics → evaluate.
    Mode B (default): AI rubrics from wiki + graph rubrics from code graph → merge → evaluate.
    """
    import os as _os
    from pydantic_ai import Agent, RunContext
    from pydantic_ai_skills import SkillsToolset
    from pydantic_ai_skills.directory import SkillsDirectory
    from pydantic_ai_skills.local import LocalSkillScriptExecutor

    def dbg(msg: str) -> None:
        if verbose:
            console.print(f"[dim]{msg}[/dim]")

    _user_id = user_id or _os.environ.get("POTPIE_USER_ID", "defaultuser")

    # ── Validate project / repo ─────────────────────────────────────────────
    if not project_id and not repo:
        console.print("[bold red]Error:[/bold red] Provide --project or --repo")
        raise click.Abort()

    # ── Resolve wiki directory ──────────────────────────────────────────────
    resolved_wiki_dir: Optional[Path] = None
    if wiki_dir:
        candidate = Path(wiki_dir)
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        resolved_wiki_dir = candidate.resolve()
        if not resolved_wiki_dir.exists():
            console.print(
                f"[bold red]Error:[/bold red] Wiki directory not found: {resolved_wiki_dir}"
            )
            raise click.Abort()
    else:
        auto_candidates = [
            Path(".repowiki/en/content"),
            Path(".codewiki"),
            Path(".deepwiki-open"),
            Path(".deepwiki"),
        ]
        for cand in auto_candidates:
            if cand.exists():
                resolved_wiki_dir = cand.resolve()
                console.print(f"[dim]Auto-detected wiki directory: {resolved_wiki_dir}[/dim]")
                break

    md_count = len(list(resolved_wiki_dir.rglob("*.md"))) if resolved_wiki_dir else 0
    wiki_display = str(resolved_wiki_dir) if resolved_wiki_dir else "(none found)"
    proj_display = project_id or f"(resolve from repo={repo})"
    mode_display = f"A — reference-docs  ({reference_docs_dir})" if reference_docs_dir else "B — AI + graph rubrics"

    console.print(Panel.fit(
        f"[bold cyan]Project:[/bold cyan]        {proj_display}\n"
        f"[bold cyan]Wiki dir:[/bold cyan]       {wiki_display}\n"
        f"[bold cyan]Wiki files:[/bold cyan]     {md_count} markdown file(s)\n"
        f"[bold cyan]Mode:[/bold cyan]           {mode_display}\n"
        f"[bold cyan]Context window:[/bold cyan] {context_window or 120000:,} tokens\n"
        f"[bold cyan]Output:[/bold cyan]         {output}",
        title="📊 Wiki Evaluation (skill)",
        border_style="cyan",
    ))

    # ── Build skill script args dict ────────────────────────────────────────
    script_args: dict = {}
    if project_id:
        script_args["project-id"] = project_id
    elif repo:
        script_args["repo"] = repo
    if resolved_wiki_dir:
        script_args["wiki-dir"] = str(resolved_wiki_dir)
    if reference_docs_dir:
        script_args["reference-docs-dir"] = reference_docs_dir
        script_args["reference-docs-weight"] = reference_docs_weight
    else:
        script_args["ai-weight"] = ai_weight
        script_args["graph-weight"] = graph_weight
    if context_window:
        script_args["context-window"] = context_window
    if output:
        script_args["output"] = output
    if model:
        script_args["model"] = model
    script_args["user-id"] = _user_id

    # ── Build agent prompt ──────────────────────────────────────────────────
    user_prompt = (
        f"Evaluate the wiki documentation quality using the wiki-evaluator skill.\n"
        f"Run the wiki-evaluator skill's evaluate_wiki script with these args:\n"
        f"  {script_args}\n\n"
        f"IMPORTANT: run_skill_script takes args as a dict, not a list.\n"
        f" Use: skill_name='wiki-evaluator', script_name='scripts/evaluate_wiki.py',"
        f" args={script_args}"
    )

    # ── Resolve skills directory ────────────────────────────────────────────
    skills_path = Path(skills_dir)
    if not skills_path.is_absolute():
        skills_path = Path(__file__).parent / skills_path

    # ── Build model and executor ────────────────────────────────────────────
    model_name = model or _os.environ.get("CHAT_MODEL", "github_copilot/gpt-4o")
    _model = _make_model(model_name)

    if verbose:
        executor = StreamingLocalSkillScriptExecutor(
            callback=_verbose_skill_stream_callback(),
            timeout=timeout,
        )
    else:
        executor = LocalSkillScriptExecutor(timeout=timeout)

    skills_dir_obj = SkillsDirectory(path=str(skills_path), script_executor=executor)
    skills_toolset = SkillsToolset(directories=[skills_dir_obj])

    agent = Agent(
        model=_model,
        instructions="You are a wiki documentation quality evaluator.",
        toolsets=[skills_toolset],
    )

    @agent.instructions
    async def add_skills(ctx: RunContext) -> str | None:
        return await skills_toolset.get_instructions(ctx)

    console.print(f"\n[bold green]🚀 Running wiki-evaluator skill via agent...[/bold green]\n")
    dbg(f"Prompt: {user_prompt}")

    async with agent.iter(user_prompt) as agent_run:
        dbg("Agent started, iterating nodes...")
        async for node in agent_run:
            dbg(f"Node: {type(node).__name__}")
            if Agent.is_call_tools_node(node):
                for part in node.model_response.parts:
                    if hasattr(part, "tool_name"):
                        console.print(f"\n[dim cyan]🔧 {part.tool_name}[/dim cyan]")
                        if verbose and hasattr(part, "args"):
                            dbg(f"  args: {part.args}")
            elif Agent.is_end_node(node):
                console.print(f"\n[bold green]✅ Done:[/bold green]\n")
                console.print(Markdown(str(node.data.output)))

    # ── Pretty-print report if the JSON output file was written ────────────
    import json as _json

    report_json = Path(output) if output.endswith(".json") else Path(output).with_suffix(".json")

    if report_json.exists():
        try:
            report = _json.loads(report_json.read_text())

            overall_pct = report.get("overall_pct", f"{report.get('overall_score', 0) * 100:.1f}%")
            met = report.get("met_criteria", "?")
            total = report.get("total_criteria", "?")

            table = Table(
                title="📊 Evaluation Results",
                show_header=True,
                header_style="bold magenta",
            )
            table.add_column("Category", style="cyan")
            table.add_column("Score", style="green", justify="right")
            table.add_column("Met/Total", style="blue", justify="right")

            for cat, data in report.get("category_scores", {}).items():
                if isinstance(data, dict):
                    score = data.get("score", 0)
                    c_met = data.get("met", "?")
                    c_total = data.get("total", "?")
                else:
                    score = float(data)
                    c_met = "?"
                    c_total = "?"
                pct = f"{score * 100:.1f}%"
                status = "✅" if score >= 0.7 else "❌"
                table.add_row(f"{status} {cat}", pct, f"{c_met}/{c_total}")

            console.print(table)

            color = (
                "green" if float(report.get("overall_score", 0)) >= 0.7
                else "yellow" if float(report.get("overall_score", 0)) >= 0.4
                else "red"
            )
            console.print(
                f"\n[bold]Overall score: [{color}]{overall_pct}[/{color}]"
                f"  ({met}/{total} criteria met)[/bold]"
            )
            console.print(f"\n[dim]Full report: {report_json.resolve()}[/dim]")
        except Exception as exc:
            console.print(f"[yellow]Report at {report_json} could not be parsed for display: {exc}[/yellow]")


# ============================================================================
# EVAL COMMAND
# ============================================================================


@cli.command()
@click.option("--prompt", default="evaluation/qna/prompt.txt", show_default=True,
              help="Path to prompt file describing the evaluation task")
@click.option("--skills-dir", default=".kiro/skills", show_default=True,
              help="Directory containing skill definitions")
@click.option("--timeout", "-t", default=3600, show_default=True, type=int,
              help="Timeout in seconds for the skill script executor")
@click.option("--verbose", "-v", is_flag=True, default=False,
              help="Show debug logging (node types, executor steps, tool args)")
@click.option("--debug-log", default=None, metavar="FILE",
              help="Append per-rubric LLM judge trace to FILE (passed to evaluate_qna.py --debug-log)")
def eval(prompt: str, skills_dir: str, timeout: int, verbose: bool, debug_log: Optional[str]):
    """
    🧪 Evaluate agent response quality using the potpie-evaluator skill.

    Uses pydantic-ai-skills to load the potpie-evaluator skill and runs
    the evaluation task described in the prompt file.

    Examples:
        potpie-cli eval
        potpie-cli eval --verbose
        potpie-cli eval --prompt evaluation/qna/prompt.txt
        potpie-cli eval --skills-dir .kiro/skills
        potpie-cli eval --timeout 900
        potpie-cli eval --debug-log /tmp/qna_judge_trace.log
    """
    asyncio.run(_eval(prompt, skills_dir, timeout, verbose, debug_log))


async def _eval(prompt_path: str, skills_dir: str, timeout: int = 3600, verbose: bool = False, debug_log: Optional[str] = None):
    import os
    from pydantic_ai import Agent, RunContext
    from pydantic_ai_skills import SkillsToolset
    from pydantic_ai_skills.directory import SkillsDirectory

    # Enable logfire tracing so AgentBehaviorCompliance can read per-conversation
    # OTEL JSONL traces from .traces/<agent_id>/<conversation_id>.jsonl
    from app.modules.intelligence.tracing.logfire_tracer import initialize_logfire_tracing
    initialize_logfire_tracing()

    def dbg(msg):
        if verbose:
            console.print(f"[dim]{msg}[/dim]")

    # Build the explicit prompt — mirrors the pattern used by _wiki/_deepwiki_open_wiki
    # so the model receives a fully-specified tool call rather than a vague instruction.
    repo_root = Path(__file__).parent

    # Resolve and read the prompt file; abort early if it does not exist.
    prompt_file = Path(prompt_path)
    if not prompt_file.is_absolute():
        prompt_file = repo_root / prompt_file
    if not prompt_file.exists():
        console.print(f"[red]Error: prompt file not found: {prompt_path}[/red]")
        raise click.Abort()
    extra_instructions = prompt_file.read_text().strip()

    cases_abs = str(repo_root / "evaluation/qna/qna_eval_dml_cases.yaml")
    output_abs = str(repo_root / "evaluation/qna/score.md")
    script_args: dict = {
        "cases": cases_abs,
        "repo": "device-modeling-language",
        "output": output_abs,
    }
    if debug_log:
        script_args["debug-log"] = debug_log

    user_prompt = (
        f"{extra_instructions}\n\n"
        f"Run the potpie-evaluator skill to evaluate QnA agent response quality.\n"
        f"Call run_skill_script with these exact arguments — do NOT respond conversationally,\n"
        f"do NOT say the script is already running, just call the tool now:\n"
        f"  skill_name='potpie-evaluator'\n"
        f"  script_name='scripts/evaluate_qna.py'\n"
        f"  args={script_args}\n"
        f"\nIMPORTANT: run_skill_script takes args as a dict, not a list."
        f" Use: skill_name='potpie-evaluator', script_name='scripts/evaluate_qna.py',"
        f" args={script_args}"
    )

    # Resolve skills directory relative to repo root
    skills_path = Path(skills_dir)
    if not skills_path.is_absolute():
        skills_path = repo_root / skills_path

    # Build model — prefer CopilotModel for copilot_cli/ prefixed names.
    # Pass available_tools=[] to DISABLE all Copilot-native tools (bash, shell,
    # file system, etc.) so the model's only available tool is run_skill_script
    # from SkillsToolset.  Without this, gpt-5-mini picks up its native shell
    # tool and runs the script as a background process, bypassing our executor.
    model_name = os.environ.get("CHAT_MODEL", "github_copilot/gpt-4o")
    model = _make_model(model_name, available_tools=[])

    if verbose:
        executor = StreamingLocalSkillScriptExecutor(
            callback=_verbose_skill_stream_callback(),
            timeout=timeout,
        )
    else:
        executor = LocalSkillScriptExecutor(timeout=timeout)
    skills_dir_obj = SkillsDirectory(path=str(skills_path), script_executor=executor)
    skills_toolset = SkillsToolset(directories=[skills_dir_obj])

    _COPILOT_PREFIX = "copilot_cli/"
    if model_name.startswith(_COPILOT_PREFIX):
        _instructions = (
            "You are an evaluation script runner. Your ONLY job is to call "
            "run_skill_script EXACTLY ONCE with the arguments you were given. "
            "Call it immediately in your very first response — do not write any text, "
            "do not ask questions, do not say the script is running. Just call the tool.\n"
            "After the tool returns its result, output the result as your final answer "
            "and STOP. NEVER call run_skill_script a second time."
        )
    else:
        _instructions = "You are a helpful evaluation assistant."

    agent = Agent(
        model=model,
        instructions=_instructions,
        toolsets=[skills_toolset],
    )

    @agent.instructions
    async def add_skills(ctx: RunContext) -> str | None:
        return await skills_toolset.get_instructions(ctx)

    console.print(f"\n[bold cyan]🧪 Running eval via pydantic-ai-skills[/bold cyan]")
    console.print(f"[dim]Prompt: {user_prompt}[/dim]\n")
    dbg("Building agent...")

    from pydantic_ai.usage import UsageLimits

    async with agent.iter(
        user_prompt,
        usage_limits=UsageLimits(request_limit=3),
    ) as agent_run:
        dbg("Agent started, iterating nodes...")
        script_run_count = 0
        script_just_ran = False  # set True after run_skill_script node is processed;
                                 # checked at top of the NEXT iteration to break before
                                 # the model's summarisation request (which would send
                                 # the full tool output back and blow the token limit).
        async for node in agent_run:
            # Break BEFORE advancing to the next node when the script already ran.
            # At this point the previous CallToolsNode (run_skill_script) has
            # already executed and streamed its output; score.md is written.
            # The next node would be a model request to summarise ~372K tokens —
            # we skip that entirely.
            if script_just_ran:
                dbg("Script output received — stopping before summarisation request.")
                break

            dbg(f"Node: {type(node).__name__}")
            if Agent.is_call_tools_node(node):
                has_script_call = any(
                    getattr(p, "tool_name", None) == "run_skill_script"
                    for p in node.model_response.parts
                )
                if has_script_call:
                    script_run_count += 1
                    if script_run_count > 1:
                        # Duplicate: break before the tool runs again.
                        dbg("Duplicate run_skill_script detected — stopping agent loop.")
                        break
                    # First call: let it execute (iterator advances on next __anext__),
                    # then break at the top of the following iteration.
                    script_just_ran = True

                # Log every model-response part so it's clear what was called.
                # tool_name is on ToolCallPart; TextPart has content/text.
                for part in node.model_response.parts:
                    tool_name = getattr(part, "tool_name", None)
                    if tool_name:
                        console.print(f"\n[dim cyan]🔧 {tool_name}[/dim cyan]")
                        if verbose:
                            dbg(f"  args: {getattr(part, 'args', {})}")
                    elif verbose:
                        text = getattr(part, "content", None) or getattr(part, "text", None)
                        if text:
                            dbg(f"  [text part] {str(text)[:300]}")
            elif Agent.is_end_node(node):
                console.print(f"\n[bold green]✅ Result:[/bold green]\n")
                console.print(Markdown(str(node.data.output)))


# ============================================================================
# MAIN ENTRY POINT
# ============================================================================

if __name__ == "__main__":
    try:
        cli()
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user[/yellow]")
        sys.exit(130)
