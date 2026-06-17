Feature: source_pcode_flows_slow_limits_slow_limits
====================================================

Feature Name
------------
SlowLimits — Slow power-limit resolution and commit flow for CCPs and ring interconnect

Feature Description
-------------------
The SlowLimits feature computes, tracks, and commits "slow" (coarse/granular) power limits for the platform's Coherent Compute Partitions (CCPs) and the ring interconnect. It aggregates limit inputs from multiple sources, selects the most-restrictive effective limit (lowest ratio), records the reason(s) each limit was chosen (Platform Limit Reasons / RAPL reasons), preserves resolved limits across firmware updates, and applies changes by notifying other subsystems (e.g., GPSS and ring power state machinery).

This solves:
- Consolidation of multiple power-capping inputs into a single applied limit per CCP and for the ring.
- Traceability of why a given limit was applied (diagnostic PLR / RAPL reason tracking).
- Safe commit semantics that only trigger downstream updates when effective limits change.

Key Classes and Functions
-------------------------

- init (source/pcode/flows/slow_limits/slow_limits/slow_limits.cpp:12)  
  Initialize SlowLimits internal state. Sets all slow-limit variables to a default "no limit" sentinel (0xFF), prepares CCP and ring limit bookkeeping, preserves resolved limits across firmware updates where appropriate, and clears temporary variables used during a resolution cycle.

- register_transactions (source/pcode/flows/slow_limits/slow_limits/slow_limits.cpp:35)  
  Register slow-limits related transaction/event handlers. This function hooks resolve and commit handlers into the system event mechanism so limit resolution runs at the appropriate times.

- register_transactions (declaration) (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:37)  
  Declaration for transaction registration and the public setter prototypes used by other components to inject limits and limit reasons.

- resolve_ccp_slow_limits_tx (source/pcode/flows/slow_limits/slow_limits/slow_limits.cpp:45)  
  Resolve the effective slow limit for an individual CCP. Iterates through all configured limit sources for the given CCP, selects the most restrictive (smallest) valid ratio, and records the reason(s) that produced that limit. Prepares per-CCP resolved limit state used by commit.

- resolve_ring_slow_limits_tx (source/pcode/flows/slow_limits/slow_limits/slow_limits.cpp:97)  
  Resolve the effective slow limit for the ring interconnect. Like the CCP resolver, it examines all ring limit sources, picks the minimal valid ratio, and records the associated limit reasons.

- commit_slow_limits_tx (source/pcode/flows/slow_limits/slow_limits/slow_limits.cpp:145)  
  Commit the resolved limits into runtime state and trigger follow-up actions. If the resolved CCP or ring limits changed since the last commit, this function raises notifications/events so GPSS and ring power-state logic can update hardware/frequency/power behavior accordingly.

- commit_slow_limits_tx (declaration) (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:85)  
  Interface declaration for the commit transaction entry point.

- set_ccp_limit (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:40)  
  Inline setter: update a specific CCP limit entry for a configured limit source ID. Used by other modules (limit sources) to publish their limit suggestions.

- set_ring_limit (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:44)  
  Inline setter: update ring limit entries for a configured limit source ID.

- set_ccp_rapl_limit_reasons (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:48)  
  Inline setter: publish RAPL (Running Average Power Limit) limit reasons for a CCP. Used to attribute why RAPL-based capping was applied.

- set_ring_rapl_limit_reasons (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:52)  
  Inline setter: publish RAPL limit reasons for the ring interconnect.

- get_resolved_ccp_limit (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:56)  
  Accessor: return the currently resolved limit for a given CCP ID (the limit value that would be / is applied).

- get_ccp_plr (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:64)  
  Accessor: return the Platform Limit Reason (PLR) recorded for a specific CCP. Used for diagnostics and reporting why throttling occurred.

- get_ccp_limit (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:73)  
  Accessor: return a configured CCP limit value for a given source ID and CCP ID (backend query into the multi-d array of limits).

- get_ccp_rapl_limit_reasons (source/pcode/flows/slow_limits/slow_limits/slow_limits.h:77)  
  Accessor: return the RAPL limit reason flags for a specified CCP (diagnostic).

Local Interactions
------------------
The cluster is organized around three main phases: initialization, resolution, and commit. The primary flow is:

- init initializes internal tables and sentinel values.
- register_transactions registers resolution and commit handlers with the event/transaction system.
- resolve_ccp_slow_limits_tx resolves per-CCP effective limits (iterating sources, selecting minimum, recording reasons).
- resolve_ring_slow_limits_tx resolves effective ring limit in the same manner.
- commit_slow_limits_tx uses the resolved values to update runtime state and raise events if anything changed.

(approximate call graph)
Mermaid sequence diagram (approximate call graph):

```mermaid
sequenceDiagram
    participant Commit as commit_slow_limits_tx
    participant Init as init
    participant Reg as register_transactions
    participant ResolveCCP as resolve_ccp_slow_limits_tx
    participant ResolveRing as resolve_ring_slow_limits_tx
    participant SetCCP as set_ccp_limit
    participant SetRing as set_ring_limit
    participant SetCCPRAPL as set_ccp_rapl_limit_reasons
    participant SetRingRAPL as set_ring_rapl_limit_reasons
    participant GetResolvedCCP as get_resolved_ccp_limit
    participant GetResolvedRing as get_resolved_ring_limit

    Commit->>Init: ensure initialization (calls init)
    Commit->>Reg: ensure handlers registered (calls register_transactions)
    Commit->>ResolveCCP: resolve per-CCP limits (calls resolve_ccp_slow_limits_tx)
    Commit->>ResolveRing: resolve ring limit (calls resolve_ring_slow_limits_tx)
    ResolveCCP->>SetCCP: (reads configured CCP limits) (inferred, unverified)
    ResolveCCP->>SetCCPRAPL: (reads/writes RAPL reasons) (inferred, unverified)
    ResolveRing->>SetRing: (reads configured ring limits) (inferred, unverified)
    ResolveRing->>SetRingRAPL: (reads/writes RAPL reasons) (inferred, unverified)
    Commit->>GetResolvedCCP: read resolved CCP limits for commit
    Commit->>GetResolvedRing: read resolved ring limit for commit (inferred, unverified)
```

Explicit intra-cluster call relationships (from the local call edges):
- commit_slow_limits_tx → init
- commit_slow_limits_tx → register_transactions
- commit_slow_limits_tx → resolve_ccp_slow_limits_tx
- commit_slow_limits_tx → resolve_ring_slow_limits_tx
- commit_slow_limits_tx → set_ccp_limit
- commit_slow_limits_tx → set_ring_limit
- commit_slow_limits_tx → set_ccp_rapl_limit_reasons
- commit_slow_limits_tx → set_ring_rapl_limit_reasons
- commit_slow_limits_tx → get_resolved_ccp_limit
- commit_slow_limits_tx → (get_resolved_ring_limit) — present in call edges though not declared above
- commit_slow_limits_tx → get_ccp_plr
- commit_slow_limits_tx → get_ring_plr
- commit_slow_limits_tx → get_ccp_limit
- commit_slow_limits_tx → get_ccp_rapl_limit_reasons

Notes:
- The resolve_* functions iterate over configured limit sources and select the minimum valid ratio while tagging the limit reasons (PLR / RAPL) that produced the chosen value.
- The commit path is careful to only raise downstream updates (e.g., GPSS / ring updates) when values actually change, preserving stable state otherwise.

External Dependencies
---------------------
Calls this cluster makes to external systems:
- min / max: utility functions used during selection of the most restrictive ratio.
- in_progress: used to detect whether another operation (e.g., firmware update) is active and to preserve resolved limits across updates.
- REGISTER_SLOW_EVENT_HANDLER: external macro/function used to register resolve/commit handlers with the slow-event/transaction system.
- get_all_ccp_mask: used to iterate or determine which CCPs are present/active when resolving limits.
- get_pcps_ratios: used by resolution logic to obtain PCPS (per-CCP power state) ratios that may influence limit selection.
- get_ring_plr, get_ccp_plr: read-only external accessors (also listed as external callers into this cluster) used for PLR evaluation.

External callers into this cluster (entry points other subsystems invoke):
- set_ring_rapl_limit_reasons
- get_ccp_plr
- get_ring_plr
- init
- register_transactions
- set_ccp_limit
- get_resolved_ccp_limit
- get_resolved_ring_limit
- get_ccp_rapl_limit_reasons
- set_ring_limit

These functions form the public API by which other platform code publishes limit suggestions, queries resolved limits, and receives reason/PLR diagnostics.

Summary
-------
The SlowLimits feature centralizes slow-power-limit aggregation, reason tracking, and commit logic for CCPs and the ring interconnect. It provides deterministic selection of the most restrictive limit, preserves state across disruptions, exposes diagnostic accessors (PLR / RAPL reasons), and integrates with the platform's event/transaction system to safely apply changes.