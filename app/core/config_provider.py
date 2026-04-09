import os
from typing import List, Optional, Any

from dotenv import load_dotenv

from .storage_strategies import (
    S3StorageStrategy,
    GCSStorageStrategy,
    AzureStorageStrategy,
)

load_dotenv()


class MediaServiceConfigError(Exception):
    pass


class ConfigProvider:
    _neo4j_override: dict | None = None  # Class-level override for library usage

    def __init__(self):
        self.neo4j_config = {
            "uri": os.getenv("NEO4J_URI"),
            "username": os.getenv("NEO4J_USERNAME"),
            "password": os.getenv("NEO4J_PASSWORD"),
        }
        self.github_key = os.getenv("GITHUB_PRIVATE_KEY")
        self.is_development_mode = os.getenv("isDevelopmentMode", "disabled")
        self.is_multimodal_enabled = os.getenv("isMultimodalEnabled", "auto")
        self.gcp_project_id = os.getenv("GCS_PROJECT_ID")
        self.gcp_bucket_name = os.getenv("GCS_BUCKET_NAME")
        self.google_application_credentials = os.getenv(
            "GOOGLE_APPLICATION_CREDENTIALS"
        )
        self.object_storage_provider = os.getenv(
            "OBJECT_STORAGE_PROVIDER", "auto"
        ).lower()

        self.s3_bucket_name = os.getenv("S3_BUCKET_NAME")
        self.aws_region = os.getenv("AWS_REGION")
        self.aws_access_key = os.getenv("AWS_ACCESS_KEY_ID")
        self.aws_secret_key = os.getenv("AWS_SECRET_ACCESS_KEY")

        # Strategy registry
        self._storage_strategies = {
            "s3": S3StorageStrategy(),
            "gcs": GCSStorageStrategy(),
            "azure": AzureStorageStrategy(),
        }

    @classmethod
    def set_neo4j_override(cls, config: dict | None) -> None:
        """Set a global Neo4j config override for library usage.

        This allows the PotpieRuntime library to inject Neo4j config
        without relying on environment variables.

        Args:
            config: Dict with 'uri', 'username', 'password' keys, or None to clear
        """
        cls._neo4j_override = config

    @classmethod
    def clear_neo4j_override(cls) -> None:
        """Clear the Neo4j config override."""
        cls._neo4j_override = None

    def get_neo4j_config(self) -> dict:
        """Get Neo4j config, preferring override if set."""
        if ConfigProvider._neo4j_override is not None:
            return ConfigProvider._neo4j_override
        return self.neo4j_config

    def get_github_key(self):
        """Return GitHub App private key, with literal \\n converted to newlines.

        When GITHUB_PRIVATE_KEY is set in .env or deployment config, newlines are
        often stored as the two characters \\n. GitHub's JWT auth requires a valid
        PEM key; without real newlines the JWT is invalid and API returns 401
        'A JSON web token could not be decoded'.
        """
        if not self.github_key:
            return self.github_key
        return self.github_key.replace("\\n", "\n").strip()

    def is_github_configured(self):
        """Check if GitHub credentials are configured."""
        return bool(self.github_key and os.getenv("GITHUB_APP_ID"))

    def get_demo_repo_list(self):
        return [
            {
                "id": "demo8",
                "name": "langchain",
                "full_name": "langchain-ai/langchain",
                "private": False,
                "url": "https://github.com/langchain-ai/langchain",
                "owner": "langchain-ai",
            },
            {
                "id": "demo6",
                "name": "cal.com",
                "full_name": "calcom/cal.com",
                "private": False,
                "url": "https://github.com/calcom/cal.com",
                "owner": "calcom",
            },
            {
                "id": "demo9",
                "name": "electron",
                "full_name": "electron/electron",
                "private": False,
                "url": "https://github.com/electron/electron",
                "owner": "electron",
            },
            {
                "id": "demo10",
                "name": "openclaw",
                "full_name": "openclaw/openclaw",
                "private": False,
                "url": "https://github.com/openclaw/openclaw",
                "owner": "openclaw",
            },
            {
                "id": "demo11",
                "name": "pydantic-ai",
                "full_name": "pydantic/pydantic-ai",
                "private": False,
                "url": "https://github.com/pydantic/pydantic-ai",
                "owner": "pydantic",
            },
        ]

    def get_redis_url(self):
        redishost = os.getenv("REDISHOST", "localhost")
        redisport = int(os.getenv("REDISPORT", 6379))
        redisuser = os.getenv("REDISUSER", "")
        redispassword = os.getenv("REDISPASSWORD", "")
        # Construct the Redis URL
        if redisuser and redispassword:
            redis_url = f"redis://{redisuser}:{redispassword}@{redishost}:{redisport}/0"
        else:
            redis_url = f"redis://{redishost}:{redisport}/0"
        return redis_url

    def get_is_development_mode(self):
        return self.is_development_mode == "enabled"

    def get_is_multimodal_enabled(self) -> bool:
        """
        Determine if multimodal functionality is enabled.

        Logic:
        - "disabled": Always disabled regardless of GCP vars
        - "enabled": Force enabled (requires GCP vars, will fail if missing)
        - "auto": Automatic detection based on GCP variable presence (default)
        """

        if self.is_multimodal_enabled.lower() == "disabled":
            return False
        if self.is_multimodal_enabled.lower() == "enabled":
            return True
        else:  # "auto" mode
            return self._detect_object_storage_dependencies()[0]

    def get_media_storage_backend(self) -> str:
        _, backend = self._detect_object_storage_dependencies()
        return backend

    def get_object_storage_descriptor(self) -> dict[str, Any]:
        backend = self.get_media_storage_backend()
        strategy = self._storage_strategies.get(backend)

        if not strategy:
            raise MediaServiceConfigError(f"Unsupported storage provider: {backend}")

        try:
            return strategy.get_descriptor(self)
        except ValueError as e:
            raise MediaServiceConfigError(str(e)) from e

    def _detect_object_storage_dependencies(self) -> tuple[bool, str]:
        # Check explicit provider selection first
        if (
            self.object_storage_provider != "auto"
            and self.object_storage_provider in self._storage_strategies
        ):
            strategy = self._storage_strategies[self.object_storage_provider]
            is_ready = strategy.is_ready(self)
            return is_ready, self.object_storage_provider

        # Auto-detection: return first ready provider
        for provider, strategy in self._storage_strategies.items():
            if strategy.is_ready(self):
                return True, provider

        return False, "none"

    @staticmethod
    def get_stream_ttl_secs() -> int:
        return int(os.getenv("REDIS_STREAM_TTL_SECS", "900"))  # 15 minutes

    @staticmethod
    def get_stream_maxlen() -> int:
        return int(os.getenv("REDIS_STREAM_MAX_LEN", "1000"))

    @staticmethod
    def get_stream_prefix() -> str:
        return os.getenv("REDIS_STREAM_PREFIX", "chat:stream")

    def get_code_provider_type(self) -> str:
        """Get configured code provider type (default: github)."""
        return os.getenv("CODE_PROVIDER", "github").lower()

    def get_code_provider_base_url(self) -> Optional[str]:
        """Get code provider base URL (for self-hosted instances)."""
        return os.getenv("CODE_PROVIDER_BASE_URL")

    def get_code_provider_token(self) -> Optional[str]:
        """Get primary code provider token (PAT)."""
        return os.getenv("CODE_PROVIDER_TOKEN")

    def get_code_provider_token_pool(self) -> List[str]:
        """Get code provider token pool for rate limit distribution."""
        token_pool_str = os.getenv("CODE_PROVIDER_TOKEN_POOL", "")
        return [t.strip() for t in token_pool_str.split(",") if t.strip()]

    def get_code_provider_username(self) -> Optional[str]:
        """Get code provider username (for Basic Auth)."""
        return os.getenv("CODE_PROVIDER_USERNAME")

    def get_code_provider_password(self) -> Optional[str]:
        """Get code provider password (for Basic Auth)."""
        return os.getenv("CODE_PROVIDER_PASSWORD")

    @staticmethod
    def is_lightrag_ingest_enabled() -> bool:
        """Post-parse sync of Neo4j graph into LightRAG (ainsert_custom_kg)."""
        return os.getenv("LIGHTRAG_INGEST_ENABLED", "false").lower() in (
            "1",
            "true",
            "yes",
        )

    @staticmethod
    def get_lightrag_working_dir() -> str:
        """Directory for LightRAG JsonKV / NanoVectorDB / NetworkX files."""
        return os.getenv("LIGHTRAG_WORKING_DIR", "lightrag_storage")

    @staticmethod
    def get_lightrag_embedding_model() -> str:
        """Sentence-transformers model name; align with inference embeddings when possible."""
        # Default matches InferenceService (all-MiniLM-L6-v2, 384-d).
        return os.getenv("LIGHTRAG_EMBEDDING_MODEL", "all-MiniLM-L6-v2")

    @staticmethod
    def get_lightrag_embedding_dim() -> int:
        return int(os.getenv("LIGHTRAG_EMBEDDING_DIM", "384"))

    @staticmethod
    def get_lightrag_project_id() -> Optional[str]:
        """Default Neo4j repoId for CLI ``lightrag ingest`` when no ID argument."""
        raw = os.getenv("LIGHTRAG_PROJECT_ID", "").strip()
        return raw or None

    @staticmethod
    def get_lightrag_query_model() -> str:
        """LiteLLM model for ``lightrag query`` (falls back to CHAT_MODEL)."""
        return (
            os.getenv("LIGHTRAG_QUERY_MODEL", "").strip()
            or os.getenv("CHAT_MODEL", "").strip()
            or os.getenv("INFERENCE_MODEL", "").strip()
            or "gpt-4o-mini"
        )

    @staticmethod
    def get_graph_rag_query_model() -> str:
        """LiteLLM model for Neo4j-native graph RAG (keywords + answer)."""
        return (
            os.getenv("GRAPH_RAG_QUERY_MODEL", "").strip()
            or os.getenv("CHAT_MODEL", "").strip()
            or os.getenv("INFERENCE_MODEL", "").strip()
            or "gpt-4o-mini"
        )

    @staticmethod
    def get_graph_rag_vector_top_k() -> int:
        """Initial vector index hits before merging / expansion."""
        return int(os.getenv("GRAPH_RAG_VECTOR_TOP_K", "40"))

    @staticmethod
    def get_graph_rag_context_node_cap() -> int:
        """Max nodes included in assembled context after ranking."""
        return int(os.getenv("GRAPH_RAG_CONTEXT_NODE_CAP", "24"))

    @staticmethod
    def get_graph_rag_neighbor_hops_local() -> int:
        """Graph expansion hops for local/hybrid modes (1–3)."""
        return max(1, min(3, int(os.getenv("GRAPH_RAG_NEIGHBOR_HOPS_LOCAL", "2"))))

    @staticmethod
    def get_graph_rag_keyword_node_limit() -> int:
        """Cap for keyword-based node matches in Neo4j."""
        return int(os.getenv("GRAPH_RAG_KEYWORD_NODE_LIMIT", "30"))

    @staticmethod
    def get_graph_rag_max_context_chars() -> int:
        """Soft cap on context string length (characters)."""
        return int(os.getenv("GRAPH_RAG_MAX_CONTEXT_CHARS", "48000"))

    @staticmethod
    def get_graph_rag_query_temperature() -> float:
        return float(os.getenv("GRAPH_RAG_QUERY_TEMPERATURE", "0.3"))


config_provider = ConfigProvider()
