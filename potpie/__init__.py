"""
PotpieRuntime - Native Python library for Potpie's code intelligence capabilities.

This library provides direct access to Potpie's core features without requiring
REST API calls, enabling embedding of code intelligence into Python applications.

Example:
    >>> from potpie import PotpieRuntime, RuntimeConfig
    >>>
    >>> config = RuntimeConfig(
    ...     postgres_url="postgresql://user:pass@localhost:5432/potpie",
    ...     neo4j_uri="bolt://localhost:7687",
    ...     neo4j_username="neo4j",
    ...     neo4j_password="password",
    ... )
    >>>
    >>> async with PotpieRuntime(config) as runtime:
    ...     # User context is passed per-operation, not at runtime creation
    ...     project_id = await runtime.projects.register(
    ...         repo_name="owner/repo",
    ...         branch_name="main",
    ...         user_id="user-123",
    ...     )
    ...     print(f"Registered project: {project_id}")

Or from environment:
    >>> from potpie import PotpieRuntime
    >>> runtime = PotpieRuntime.from_env()
"""

# NOTE: All public symbols are loaded lazily via __getattr__ so that merely
# *importing* the potpie package (e.g. when Python resolves potpie.discovery
# as a subpackage) does not trigger the heavy dependency chain:
#   potpie.runtime → potpie.core.neo4j → neo4j driver → pandas.NA
#
# Callers who do `from potpie import PotpieRuntime` still get the same object —
# the import just happens on first access instead of at package load time.

__version__ = "0.1.0"

__all__ = [
    # Main entry point
    "PotpieRuntime",
    # Configuration
    "RuntimeConfig",
    "RuntimeConfigBuilder",
    # Types
    "ProjectInfo",
    "ProjectStatus",
    "ParsingResult",
    "UserInfo",
    "RepositoryInfo",
    "RepositoryStatus",
    "VolumeInfo",
    # Agent types
    "AgentRunner",
    "AgentHandle",
    "AgentInfo",
    "ChatContext",
    "ChatAgentResponse",
    "ToolCallResponse",
    "ToolCallEventType",
    # Base exception
    "PotpieError",
    # Configuration errors
    "ConfigurationError",
    # Infrastructure errors
    "DatabaseError",
    "Neo4jError",
    "RedisError",
    "NotInitializedError",
    # Domain errors
    "ProjectError",
    "ProjectNotFoundError",
    "AgentError",
    "AgentNotFoundError",
    "AgentExecutionError",
    "ParsingError",
    "UserError",
    "UserNotFoundError",
    "MediaError",
    "MediaNotFoundError",
    "ConversationError",
    "ConversationNotFoundError",
    "RepositoryError",
    "RepositoryNotFoundError",
]

# Mapping of public name → (module path, attribute name)
_LAZY: dict[str, tuple[str, str]] = {
    # Runtime
    "PotpieRuntime":         ("potpie.runtime",     "PotpieRuntime"),
    # Config
    "RuntimeConfig":         ("potpie.config",      "RuntimeConfig"),
    "RuntimeConfigBuilder":  ("potpie.config",      "RuntimeConfigBuilder"),
    # Exceptions — lightweight but kept lazy for consistency
    "PotpieError":           ("potpie.exceptions",  "PotpieError"),
    "ConfigurationError":    ("potpie.exceptions",  "ConfigurationError"),
    "DatabaseError":         ("potpie.exceptions",  "DatabaseError"),
    "Neo4jError":            ("potpie.exceptions",  "Neo4jError"),
    "RedisError":            ("potpie.exceptions",  "RedisError"),
    "NotInitializedError":   ("potpie.exceptions",  "NotInitializedError"),
    "ProjectError":          ("potpie.exceptions",  "ProjectError"),
    "ProjectNotFoundError":  ("potpie.exceptions",  "ProjectNotFoundError"),
    "AgentError":            ("potpie.exceptions",  "AgentError"),
    "AgentNotFoundError":    ("potpie.exceptions",  "AgentNotFoundError"),
    "AgentExecutionError":   ("potpie.exceptions",  "AgentExecutionError"),
    "ParsingError":          ("potpie.exceptions",  "ParsingError"),
    "UserError":             ("potpie.exceptions",  "UserError"),
    "UserNotFoundError":     ("potpie.exceptions",  "UserNotFoundError"),
    "MediaError":            ("potpie.exceptions",  "MediaError"),
    "MediaNotFoundError":    ("potpie.exceptions",  "MediaNotFoundError"),
    "ConversationError":     ("potpie.exceptions",  "ConversationError"),
    "ConversationNotFoundError": ("potpie.exceptions", "ConversationNotFoundError"),
    "RepositoryError":       ("potpie.exceptions",  "RepositoryError"),
    "RepositoryNotFoundError": ("potpie.exceptions", "RepositoryNotFoundError"),
    # Types
    "ProjectInfo":           ("potpie.types",       "ProjectInfo"),
    "ProjectStatus":         ("potpie.types",       "ProjectStatus"),
    "ParsingResult":         ("potpie.types",       "ParsingResult"),
    "UserInfo":              ("potpie.types",       "UserInfo"),
    "RepositoryInfo":        ("potpie.types",       "RepositoryInfo"),
    "RepositoryStatus":      ("potpie.types",       "RepositoryStatus"),
    "VolumeInfo":            ("potpie.types",       "VolumeInfo"),
    # Agents
    "AgentRunner":           ("potpie.agents",      "AgentRunner"),
    "AgentHandle":           ("potpie.agents",      "AgentHandle"),
    "AgentInfo":             ("potpie.agents",      "AgentInfo"),
    "ChatContext":           ("potpie.agents",      "ChatContext"),
    "ChatAgentResponse":     ("potpie.agents",      "ChatAgentResponse"),
    "ToolCallResponse":      ("potpie.agents",      "ToolCallResponse"),
    "ToolCallEventType":     ("potpie.agents",      "ToolCallEventType"),
}


def __getattr__(name: str):
    if name in _LAZY:
        module_path, attr = _LAZY[name]
        import importlib
        mod = importlib.import_module(module_path)
        obj = getattr(mod, attr)
        # Cache in module namespace so subsequent accesses are O(1)
        globals()[name] = obj
        return obj
    raise AttributeError(f"module 'potpie' has no attribute {name!r}")
