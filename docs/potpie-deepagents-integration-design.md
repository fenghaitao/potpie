# Potpie × Pydantic-Deep Integration Design

**Status:** Draft  
**Date:** 2026-04-06  
**Scope:** Integrating potpie's knowledge graph tooling and specialized agents into the pydantic-deepagents framework

---

## 1. Executive Summary

Potpie provides a rich codebase intelligence layer: a Neo4j knowledge graph, 50+ specialized tools, and a set of domain-trained system agents. Pydantic-deepagents provides a modern, composable agent framework with a polished CLI interface and a SubAgent delegation model.

This document describes the plan to unite both systems under a single interface. The pydantic-deep CLI becomes the primary entry point; potpie's tools, prompts, and domain knowledge are preserved and surfaced through pydantic-deep's abstractions.

**Core strategy: "Wrap, Don't Rewrite."**  
Potpie's value is in its tools and domain knowledge — not its agent orchestration machinery. We adapt potpie's tools and agent definitions into pydantic-deep's framework rather than duplicating or replacing them.

---

## 2. Current State

### 2.1 Existing Integration

The initial integration is already partially in place:

- **`CodeGraphToolset`** in `pydantic-deepagents/pydantic_deep/toolsets/code_graph/` exposes 4 tools:  
  `list_code_projects`, `search_codebase`, `query_code_graph`, `ask_knowledge_graph`
- **`PotpieBackend`** protocol with two concrete implementations:
  - `RestBackend` — HTTP calls to a running potpie API instance
  - `RuntimeBackend` — direct in-process calls via `PotpieRuntime`
- The CLI agent conditionally loads `CodeGraphToolset` when potpie configuration is present
- Auto-discovery of a running potpie service via `.potpie-sessions` files
- `pydantic-deep` is installed as an editable dependency from the local `pydantic-deepagents/` directory

### 2.2 Architecture Diagram

```
User
 │
 ▼
pydantic-deep CLI
 │
 ▼
Agent (pydantic-ai)
 │
 ├─── CodeGraphToolset ──► PotpieBackend (REST or Runtime)
 │                                │
 │                          ┌─────┴──────┐
 │                          │            │
 │                     RestBackend  RuntimeBackend
 │                          │            │
 │                     Potpie API    In-Process
 │                          │            │
 └─────────────────────► Neo4j / PostgreSQL
```

### 2.3 Key Files

**Pydantic-deepagents side:**

| File | Purpose |
|------|---------|
| `pydantic-deepagents/pydantic_deep/toolsets/code_graph/toolset.py` | `CodeGraphToolset` — 4 knowledge graph tools |
| `pydantic-deepagents/pydantic_deep/toolsets/code_graph/backend.py` | `PotpieBackend` protocol definition |
| `pydantic-deepagents/pydantic_deep/toolsets/code_graph/rest_backend.py` | REST implementation (HTTP to potpie API) |
| `pydantic-deepagents/pydantic_deep/toolsets/code_graph/runtime_backend.py` | Local runtime implementation (in-process) |
| `pydantic-deepagents/apps/cli/agent.py` | CLI agent factory — conditionally loads toolsets |
| `pydantic-deepagents/apps/cli/config.py` | Configuration schema including potpie settings |
| `pydantic-deepagents/apps/cli/potpie_discovery.py` | Auto-discovery of running potpie service |

**Potpie side:**

| File | Purpose |
|------|---------|
| `app/modules/intelligence/tools/tool_service.py` | Potpie tool registry — 50+ tools |
| `app/modules/intelligence/agents/agents_service.py` | 12 system agent definitions |
| `app/modules/intelligence/agents/chat_agents/pydantic_multi_agent.py` | Multi-agent orchestrator (supervisor pattern) |
| `app/modules/intelligence/agents/chat_agents/multi_agent/delegation_manager.py` | Delegation with strict context isolation |
| `app/modules/intelligence/agents/chat_agents/multi_agent/agent_factory.py` | Agent factory with per-agent tool allocation |
| `potpie/core/neo4j.py` | Neo4j connection management |

---

## 3. Design Decisions

### 3.1 Wrap, Don't Rewrite

Potpie's value lives in three places:
1. Its **tool registry** (50+ LangChain `StructuredTool` instances covering code analysis, graph queries, integrations)
2. Its **knowledge graph** (Neo4j-backed codebase model built during parsing)
3. Its **domain prompts** (role/goal/backstory/task instructions tuned per agent type)

None of these need to be rewritten. The correct approach is to build a thin adapter layer that translates potpie's tools and agent definitions into pydantic-deep's abstractions (`AbstractToolset`, `SubAgentConfig`), then route all agent execution through pydantic-deep.

The existing `CodeGraphToolset` + `RuntimeBackend` pattern (which already wraps 4 tools in-process) proves the approach is viable. We generalize it to the full registry.

### 3.2 Retire Potpie's Multi-Agent System

Potpie's supervisor→delegate orchestration pattern is architecturally equivalent to pydantic-deep's `SubAgent` system:

- Both use **tool-based delegation**: the parent agent calls a tool that spawns a child agent with a specific task
- Both support per-agent tool scoping
- Both support isolation between parent and child context

The key structural difference — **isolation vs. shared state** — is configurable in pydantic-deep. There is no architectural reason to maintain a separate orchestration system.

**Components to retire** (once migration is validated):
- `PydanticMultiAgent` — replaced by pydantic-deep's agent runtime
- `DelegationManager` — replaced by `SubAgentConfig` + pydantic-deep delegation
- `AgentFactory` — replaced by pydantic-deep's agent factory
- `PydanticRagAgent` — replaced by `CodeGraphToolset` + enhanced KG toolset

**Components to keep:**
- System agent prompts (role/goal/backstory/tasks)
- Per-agent tool allocation logic
- Integration agent configurations (JIRA, GitHub, Confluence, Linear)

### 3.3 Isolation Model

Potpie's delegation model uses strict isolation: delegates receive zero conversation history and only explicit context passed by the supervisor.

Pydantic-deep defaults to shared state but can be configured per subagent.

**Mapping:**

| Agent Category | Isolation Mode | Rationale |
|----------------|---------------|-----------|
| Integration agents (JIRA, GitHub, Confluence, Linear) | Isolated (`include_filesystem=False`) | Match potpie's security model; prevent context leakage |
| Code analysis agents (QnA, Debug, CodeGen) | Shared | Better context retention across multi-turn analysis |
| Test generation agents | Shared | Benefits from full conversation context |
| Blast radius / change analysis | Isolated | Focused, single-task queries |

---

## 4. Implementation Plan

### Task 1 — PotpieToolset Adapter *(2 days)*

**Goal:** Create a new toolset that wraps potpie's full `ToolService` registry as an `AbstractToolset`.

This generalizes the existing `CodeGraphToolset` pattern to all 50+ tools. The adapter handles translation from LangChain `StructuredTool` format to pydantic-ai `Tool` format.

**File:** `pydantic-deepagents/pydantic_deep/toolsets/potpie/tool_adapter.py`

Key responsibilities:
- Load tools from `ToolService` (or `RuntimeBackend`) at toolset initialization
- Wrap each `StructuredTool` in a pydantic-ai compatible `Tool` wrapper
- Expose tool subsets by category (graph tools, code tools, integration tools)
- Support lazy loading to avoid startup overhead when potpie is not configured

---

### Task 2 — KnowledgeGraphToolset Enhancement *(2 days)*

**Goal:** Extend the existing `CodeGraphToolset` (or create a dedicated KG toolset) with richer graph query capabilities.

**File:** Extend `pydantic-deepagents/pydantic_deep/toolsets/code_graph/toolset.py` or create a new file in the same package.

Enhancements:
- Additional Cypher query tools beyond the current 4
- Project-aware tool filtering (exclude embedding-dependent tools when project is in `INFERRING` state)
- Support for relationship traversal queries (call graphs, dependency chains)

---

### Task 3 — System Agent SubAgentConfigs *(1–2 days)*

**Goal:** Express all 12 potpie system agents as pydantic-deep `SubAgentConfig` entries.

**File:** `pydantic-deepagents/pydantic_deep/subagents_potpie.py`

For each agent, extract:
- `role`, `goal`, `backstory`, `tasks` from the existing system agent prompts
- Tool subset from the existing per-agent tool allocation in `AgentFactory`
- Isolation level per the mapping in §3.3

**Agents to port:**

| Agent | Type |
|-------|------|
| QnA Agent | Code analysis |
| Debug Agent | Code analysis |
| Code Generation Agent | Code analysis |
| LLD (Low-Level Design) Agent | Code analysis |
| Unit Test Agent | Test generation |
| Integration Test Agent | Test generation |
| Blast Radius Agent | Change analysis |
| General Purpose Agent | Generic |
| Spec Generation Agent | Generic |
| DeepWiki Open Agent | Documentation |
| SWEB Debug Agent | Specialized |

---

### Task 4 — Integration Agent Configs *(1 day)*

**Goal:** Create `SubAgentConfig` entries for JIRA, GitHub, Confluence, and Linear integration agents.

**File:** Part of `pydantic-deepagents/pydantic_deep/subagents_potpie.py`

Requirements:
- Use isolated mode (`include_filesystem=False`) for all integration agents
- Each agent receives only its specific integration tool subset
- Configs must match potpie's existing security model for third-party API access

---

### Task 5 — Auto-Project Discovery *(1 day)*

**Goal:** The CLI agent should auto-discover indexed projects at initialization and inject available project context into the system prompt.

**File:** `pydantic-deepagents/apps/cli/agent.py`

Changes:
- At agent startup, query `list_code_projects` (or equivalent runtime call)
- Inject discovered projects into the system prompt during context discovery phase
- Remove the need for manual `potpie_project_id` configuration in most cases

---

### Task 6 — Unified Configuration Validation *(1 day)*

**Goal:** Add a startup check that validates both pydantic-deep and potpie configurations are consistent.

**File:** `pydantic-deepagents/apps/cli/config.py`

Checks:
- Neo4j URI and credentials match between configs
- Target potpie project exists and is in a queryable state
- Service reachability (for REST mode) or module availability (for runtime mode)

---

### Task 7 — Error Handling Improvements *(1 day)*

**Goal:** Improve error categorization in `RuntimeBackend` so query failures are surfaced clearly to the agent rather than as opaque exceptions.

**File:** `pydantic-deepagents/pydantic_deep/toolsets/code_graph/runtime_backend.py`

Error categories to handle:
- Query timeout
- Malformed Cypher
- Missing graph index
- Invalid or unknown project ID
- Graph not yet populated (project in `PARSING` state)

---

### Task 8 — Project Context in DeepAgentDeps *(1 day)*

**Goal:** Extend `DeepAgentDeps` to carry project-aware metadata needed for conditional tool behavior.

**File:** `pydantic-deepagents/pydantic_deep/deps.py`

Fields to add:
- `project_id: str | None`
- `project_parsing_status: str | None` — used to exclude embedding tools during `INFERRING` state
- `conversation_context: dict | None` — optional carry-over for multi-turn sessions

---

### Task 9 — Custom Agent Migration *(2 days)*

**Goal:** Bridge potpie's DB-persisted custom agents (stored as `role/goal/backstory` in PostgreSQL) to dynamically constructed `SubAgentConfig` + pydantic-deep agent factory entries.

**File:** New adapter code, location TBD based on architecture review.

Requirements:
- Load custom agent definitions from the database at runtime
- Construct `SubAgentConfig` objects dynamically
- Support LLM-generated agent creation flowing through pydantic-deep

---

### Task 10 — Integration Testing & Validation *(2 days)*

**Goal:** Validate that all wrapped tools and ported agent configs produce behavior equivalent to the original potpie implementations.

Test coverage:
- All tools in `PotpieToolset` return correct results through pydantic-deep
- Each system agent `SubAgentConfig` produces equivalent responses to the original system agent
- Integration agents correctly isolate context
- Error handling (Task 7) surfaces correctly to the agent and user

---

## 5. Risks and Mitigations

### 5.1 Tool Interface Coupling

**Risk:** Potpie tools use LangChain `StructuredTool` format; pydantic-deep uses pydantic-ai `Tool` format. Schema mismatches could cause silent failures or incorrect argument marshaling.

**Mitigation:** The adapter layer (Task 1) handles all translation. The pattern is already proven in the existing `RuntimeBackend`, which wraps 4 tools in-process successfully. Extend that pattern rather than inventing a new one.

---

### 5.2 Search Index Staleness

**Risk:** The knowledge graph and search index can become stale when the codebase changes after parsing, causing agents to return outdated information without warning.

**Mitigation:** Add a freshness indicator tool that surfaces index age to the agent. Longer term: integrate cache invalidation triggered by repository webhook events.

---

### 5.3 Prompt Drift

**Risk:** System agent prompts ported from potpie's orchestration model may behave differently in pydantic-deep's execution context, producing subtly incorrect or degraded responses.

**Mitigation:** Task 10 explicitly validates behavioral equivalence for all ported agents. Expect 1–2 prompt iteration cycles before stability. Treat this as expected calibration work, not a blocker.

---

### 5.4 Isolation Gaps

**Risk:** Integration agents (GitHub, JIRA, Confluence, Linear) running in shared-state mode could inadvertently leak conversation context to external API calls or expose internal state through tool outputs.

**Mitigation:** Explicitly configure `include_filesystem=False` for all integration subagents in Task 4. This is enforced at the `SubAgentConfig` level, not left to runtime behavior.

---

### 5.5 Performance

**Risk:** The adapter wrapping layer adds latency on each tool call. Repeated identical graph queries (common in multi-turn sessions) have no caching at the agent level.

**Mitigation:** The additional latency is acceptable for the initial integration. LRU caching for repeated graph queries is explicitly listed in §6 as a future improvement. Benchmark before optimizing.

---

## 6. Future Improvements

These items are out of scope for the initial integration but should be tracked for future work:

| Item | Description |
|------|-------------|
| Agent-level query caching | LRU cache keyed on query similarity for repeated graph lookups |
| Result pagination | Streaming or paginated responses for large graph query results |
| Consolidated session history | Sync pydantic-deep conversation sessions to potpie's PostgreSQL store |
| Local parse command | Expose `PotpieRuntime.parsing.parse_project()` directly via CLI |
| Dynamic tool discovery | Plugin-based tool loading from a running potpie service |
| Model coordination | Unified model selection and routing across both systems |

---

## 7. Migration Timeline

| Phase | Weeks | Tasks | Outcome |
|-------|-------|-------|---------|
| Phase 1 | 1–2 | Tasks 1–4 | Core adapter and all agent configs in place |
| Phase 2 | 3 | Tasks 5–8 | Configuration validation, error handling, project context |
| Phase 3 | 4 | Tasks 9–10 | Custom agent migration and integration validation |
| Phase 4 | 5+ | — | Retire `PydanticMultiAgent`, `DelegationManager`, `AgentFactory` from potpie |

Phase 4 retirement should only proceed after Task 10 validation confirms behavioral equivalence across all system agents and integration agents. Keep the original potpie orchestration code intact (but unused) through Phase 3 to enable rollback if needed.

---

*Document end.*
