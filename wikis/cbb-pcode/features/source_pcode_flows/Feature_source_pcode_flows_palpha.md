Feature Name
- P-alpha (Per-core power-performance scaling) — source_pcode_flows_palpha

Feature Description
- This cluster implements the P-alpha algorithm that computes per-core scaling factors used by power/performance management. It:
  - Reads per-CCP and per-core metrics (scalability, EPB) and DFX overrides,
  - Projects and blends values (including bilinear interpolation) to produce a P-alpha multiplier for each core,
  - Publishes those multipliers to global p-alpha scaler arrays and signals the rest of the power-management stack when values change.
- It solves the problem of converting runtime scalability and Energy-Per-Bit (EPB) signals into safe, clipped per-core scaling factors that downstream power/frequency logic can consume.

Key Classes and Functions
- Palpha (source/pcode/flows/palpha/palpha.cpp:12)
  - Default constructor. Intentionally empty; initialization ordering depends on other objects.
- post_reset_init (source/pcode/flows/palpha/palpha.cpp:17)
  - Initializes per-CCP/per-core runtime arrays (for example, global/internal scalers and last-core state) after reset.
  - Uses FOREACH_BITU inner-loop to set default scalers and sentinel values.
- FOREACH_BITU (source/pcode/flows/palpha/palpha.cpp:22)
  - Inner-loop initialization block used from post_reset_init: sets default scaler = 1.0f and last_core_palpha = 255 for each core in a CCP.
- prologue_tx (source/pcode/flows/palpha/palpha.cpp:32)
  - Pre-transmission validation: verifies interpolator configuration and resolves whether the Palpha module is enabled for this run.
- resolve_core_epb_tx (source/pcode/flows/palpha/palpha.cpp:50)
  - Resolves Energy-Per-Bit (EPB) for each configured CCP. Honors DFX forced EPB values and returns early if the module is disabled.
- calc_core_scalability_tx (source/pcode/flows/palpha/palpha.cpp:59)
  - Computes an average (weighted) core scalability per CCP. Applies DFX override, or computes a running weighted average of per-core metrics.
- calc_core_palpha_tx (source/pcode/flows/palpha/palpha.cpp:83)
  - For each core in a CCP, computes the P-alpha scaling factor using bilinear interpolation from scalability and EPB inputs and updates internal staging arrays.
- commit_core_palpha_tx (source/pcode/flows/palpha/palpha.cpp:104)
  - Commits staged P-alpha scalers to global variables that other subsystems read. Applies overrides when P-alpha is forced by DFX or when disabled.
- commit_change_palpha_tx (source/pcode/flows/palpha/palpha.cpp:132)
  - If any P-alpha values changed during commit, signals the power-state manager (set_p_alpha_changed) so changes are acted upon, and clears the change flag.
- get_core_palpha_from_req (source/pcode/flows/palpha/palpha.cpp:140)
  - Given a requested frequency ratio for a core, returns the P-alpha-adjusted ratio. Applies clipping/scaling according to the most recent per-core P-alpha unless P-alpha is disabled or below floor.
- get_most_recent_palpha (source/pcode/flows/palpha/palpha.cpp:172)
  - Safely returns the most recently calculated P-alpha value for a given CCP and core (with bounds checking).
- project_scalability_to_ratio (source/pcode/flows/palpha/palpha.cpp:193)
  - Helper to project a measured scalability value from one frequency ratio to another, using a safe-division utility and clamping into [0.0, 1.0].
- resolve_is_enabled (source/pcode/flows/palpha/palpha.cpp:200)
  - Resolves whether the Palpha algorithm should be active by checking DFX disable flags and hardware turbo-disable registers, updates internal is_enabled flag accordingly.
- register_transactions (source/pcode/flows/palpha/palpha.h:70)
  - Registers periodic transactions that form the Palpha pipeline (prologue, EPB resolution, scalability calc, P-alpha calc, commit). Applies masks/timing for these transactions.

Local Interactions
- The cluster is organized around a small pipeline that produces per-core P-alpha scalers and publishes them. The observable call relationships in the codebase concentrate around resolve_is_enabled: it invokes and/or gates the majority of other functions in this cluster.
- Explicit call edges (from static call graph data) show resolve_is_enabled calling the following functions (approximate):
  - bilinear_interpolation (inferred, external helper called by calc_core_palpha_tx) — (approximate call graph)
  - check_configuration (inferred helper) — (approximate call graph)
  - RASSERT (assert utility)
  - Palpha (constructor)
  - post_reset_init
  - FOREACH_BITU
  - prologue_tx
  - resolve_core_epb_tx
  - calc_core_scalability_tx
  - calc_core_palpha_tx
  - commit_core_palpha_tx
  - commit_change_palpha_tx
  - get_core_palpha_from_req
  - get_most_recent_palpha
  - project_scalability_to_ratio
  - (resolve_is_enabled also has a self-call edge in the graph — appears as a re-evaluation path)
- (approximate call graph)
  - Mermaid sequence diagram (approximate; shows only validated call edges from the provided graph). Labeling intentionally conservative — some arrows are inferred from pipeline semantics and registration order and are marked "(inferred, unverified)".

  sequenceDiagram
    resolve_is_enabled->>prologue_tx: call
    resolve_is_enabled->>post_reset_init: call
    resolve_is_enabled->>FOREACH_BITU: call
    resolve_is_enabled->>resolve_core_epb_tx: call
    resolve_is_enabled->>calc_core_scalability_tx: call
    resolve_is_enabled->>calc_core_palpha_tx: call
    resolve_is_enabled->>commit_core_palpha_tx: call
    resolve_is_enabled->>commit_change_palpha_tx: call
    resolve_is_enabled->>get_core_palpha_from_req: call
    resolve_is_enabled->>get_most_recent_palpha: call
    resolve_is_enabled->>project_scalability_to_ratio: call
    resolve_is_enabled->>RASSERT: call
    resolve_is_enabled->>Palpha: call
    resolve_is_enabled->>bilinear_interpolation: call (inferred, unverified)
    resolve_is_enabled->>check_configuration: call (inferred, unverified)

- Typical logical pipeline (inferred from register_transactions and function responsibilities; labeled inferred):
  - prologue_tx -> resolve_core_epb_tx -> calc_core_scalability_tx -> calc_core_palpha_tx -> commit_core_palpha_tx -> commit_change_palpha_tx
  - This pipeline is what gets registered as periodic transactions and represents the usual flow of data (EPB & scalability -> per-core P-alpha -> publish). The static call graph primarily shows resolve_is_enabled as an orchestrator and gate.

External Dependencies
- Incoming (who calls into this feature)
  - System initialization and transaction framework: register_transactions, post_reset_init, and the periodic transaction runner call into prologue_tx, resolve_core_epb_tx, calc_core_scalability_tx, calc_core_palpha_tx, and commit_core_palpha_tx.
  - Other code may query results via get_core_palpha_from_req and get_most_recent_palpha.
  - External symbols noted as callers in the graph: Palpha, project_scalability_to_ratio, RASSERT, init, resolve_is_enabled, FOREACH_BITU, get_core_palpha_from_req, register_transactions, post_reset_init.
- Outgoing (what this feature depends on or calls externally)
  - Utility and math helpers: weighted_avg, result utilities, a safe-division helper used by project_scalability_to_ratio, and bilinear_interpolation routines for interpolation.
  - System configuration and state: get_coremask_by_ccp_id, get_ccp (to enumerate CCPs/cores), SAPM configuration sources (for EPB) and DFX flags (forced EPB, forced P-alpha disable/values).
  - System services: set_p_alpha_changed (signals power-state management that P-alpha values changed), tstb/value/result helpers, init helpers.
  - Hardware/register checks: reads of turbo-disable state and DFX disables via platform-specific registers or configuration sources as used by resolve_is_enabled.
- Data and shared state
  - Writes to global per-core scaler arrays (global_ia_p_alpha_pcps_scaler, internal_ia_p_alpha_pcps_scaler) and last-core sentinel values are central shared state modified by commit_core_palpha_tx and initialized in post_reset_init.
  - DFX overrides (forced values and disable flags) are read and can cause short-circuits (return early) in EPB resolution and committing.

Notes and Usage
- The Palpha pipeline is intended to run periodically via register_transactions. The algorithm is defensive: it honors DFX overrides and hardware disables, bounds-checks indices when reading most-recent values, and clips/scales requested ratios using the most recent per-core P-alpha values.
- If you are extending or debugging this feature, start by inspecting resolve_is_enabled (enable gating), the prologue and transaction registration (timing), and commit_core_palpha_tx (final publisher + DFX override logic).