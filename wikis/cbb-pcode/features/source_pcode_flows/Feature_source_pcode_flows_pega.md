Feature Name
- PEGA power/pstate/cstate command and override manager

Feature Description
- This module implements the PEGA (Power and Energy Governance Architecture) control surface exposed to p-code/pfirmware. It provides the public interface and handlers used to:
  - Accept and validate mailbox commands (set/get style) that change or query CPU power/performance state (P-state) and C-state.
  - Apply and expose per-domain and per-core overrides for P-state and C-state selection (IA / atom / GT / media / ring / PCPS families).
  - Manage PCPS / PDPS tables and lookup APIs for target pstate calculations.
  - Track and manipulate pending request masks and other state needed to coordinate asynchronous pcode work.
  - Provide a central handler used by higher-level flows (fid_to_flat_lp_id and other callers) to execute PEGA-specific commands, schedule timers and submit transactions.

Key Classes and Functions
- set_pega_cmd0 (source/pcode/flows/pega/pega.h:32)
  - Declares setter/getter style interfaces for PEGA mailbox command 0 and includes helpers for mailbox command execution, table updates, and power state overrides.
- set_pega_cmd1 (source/pcode/flows/pega/pega.h:34)
  - Additional declarations for processing command type 1; focused on command handling, power overrides, and pending request lifecycle.
- set_pega_cmd2 (source/pcode/flows/pega/pega.h:36)
  - More setter/getter declarations around PEGA commands and auxiliary operations such as mask operations and table management.
- set_pega_cmd3 (source/pcode/flows/pega/pega.h:38)
  - Adds further command APIs used by the p-code command set; used to control state transitions and command completion semantics.
- get_pega_cmd0 (source/pcode/flows/pega/pega.h:40)
  - Getter/API declarations to query PEGA state for command 0 operations (pstate/cstate introspection).
- get_pega_cmd1 (source/pcode/flows/pega/pega.h:42)
  - Getter/API declarations for command 1 style queries and responses.
- get_pega_cmd2 (source/pcode/flows/pega/pega.h:44)
  - Getter declarations providing access to internal PEGA tables and masks relevant for command 2 queries.
- get_pega_cmd3 (source/pcode/flows/pega/pega.h:46)
  - Getter declarations for command 3 style queries.
- pega_handler (source/pcode/flows/pega/pega.h:48)
  - Primary entry point for processing a PEGA command/work item. Coordinates parsing, execution, and completion of PEGA-related pcode requests.
- get_pega_override_ia (source/pcode/flows/pega/pega.h:50)
  - Accessor for IA (core/CPU) override values.
- get_pega_override_atom (source/pcode/flows/pega/pega.h:52)
  - Accessor for Atom-family overrides (if present).
- get_pega_override_gt (source/pcode/flows/pega/pega.h:54)
  - Accessor for GT (graphics) override values.
- get_pega_override_media (source/pcode/flows/pega/pega.h:56)
  - Accessor for media domain overrides.
- get_pega_override_ring (source/pcode/flows/pega/pega.h:58)
  - Accessor for ring/interconnect overrides.
- get_pega_override_pcps (source/pcode/flows/pega/pega.h:60)
  - Accessor to read current PCPS override settings (PCPS = Per-Core Performance State hints/tables).

Local Interactions
- This cluster acts as the PEGA command/override manager. The provided call edges show that a single high-level driver function (fid_to_flat_lp_id) invokes many PEGA interfaces when it needs to:
  - Translate FIDs to local processor/control-plane ids and then perform pstate/cstate work.
  - Register and dispatch transactions (register_transactions).
  - Execute PEGA command handlers and completion flows (pega_handler, pega_complete).
  - Read and write PCPS/PDPS tables (get_pstate_pcps_table, set_pstate_pcps_table, get_pstate_pdps_table, set_pstate_pdps_table).
  - Compute and schedule timing for rearm/act2 windows (calc_rearm_time, calc_act2_time).
  - Process specific command encodings (parse_cmd0, process_cmd1_cstate, pega_cmd_cstate, pega_cmd_pstate, pega_pstate_execute_cmd, pega_cstate_execute_cmd).
  - Use helper algorithms for pstate selection (calculate_target_pstate, random_pst).
  - Manage pending request masks used to serialize/coordinate asynchronous requests (set_cstate_p2u_request_pending_mask, get_cstate_p2u_request_pending_mask).
  - Iterate over bitmasks (FOREACH_BIT_64) and translate CCP/LP ids (fid_to_flat_ccp_id, fid_to_flat_lp_id).

(approximate call graph)
- The following sequence diagram is a compact overview of the main call relationships that are visible in the intra-cluster call graph. It is approximate and focuses on the primary caller fid_to_flat_lp_id invoking PEGA functionality.

```mermaid
sequenceDiagram
    participant F as fid_to_flat_lp_id
    participant P as pega_handler
    participant PC as pega_cmd_cstate
    participant PP as pega_cmd_pstate
    participant EX as pega_pstate_execute_cmd
    participant CX as pega_cstate_execute_cmd
    participant RT as register_transactions
    participant GT as get_pstate_pcps_table
    participant ST as set_pstate_pcps_table
    participant PDG as get_pstate_pdps_table
    participant PDS as set_pstate_pdps_table
    participant PAR as parse_cmd0
    participant CAL as calculate_target_pstate

    F->>P: call pega_handler (approximate)
    F->>PC: call pega_cmd_cstate
    F->>PP: call pega_cmd_pstate
    F->>EX: call pega_pstate_execute_cmd
    F->>CX: call pega_cstate_execute_cmd
    F->>RT: call register_transactions
    F->>GT: call get_pstate_pcps_table
    F->>ST: call set_pstate_pcps_table
    F->>PDG: call get_pstate_pdps_table
    F->>PDS: call set_pstate_pdps_table
    F->>PAR: call parse_cmd0
    F->>CAL: call calculate_target_pstate
```

Notes on local interactions (inferred, unverified)
- Several utility functions (FOREACH_BIT_64, calc_rearm_time, calc_act2_time, random_pst, pega_complete) appear as collaborators in the flow and are used to implement iteration, timing and completion paths.
- Many of the listed functions are command parsing and execution helpers; the header groups the external-facing set/get APIs and the override accessors while the implementation (not shown) performs the actual state transitions and table bookkeeping.

External Dependencies
- External callers into this cluster (who invoke the PEGA interfaces):
  - FOREACH_BIT_64
  - get_pega_override_pcps
  - get_cstate_p2u_request_pending_mask
  - get_pega_cmd1
  - Pega (constructor / class users)
  - set_pega_cmd3
  - set_pega_cmd2
  - set_pstate_pcps_table
  - get_pega_override_ring
  - set_pega_cmd1

- What this cluster calls externally (external services/utilities it depends on):
  - get_big_ccp_mask — to obtain CCP masks for domain operations
  - sample_tsc — to read time-stamp counters for timing/rearm calculations
  - REGISTER_FAST_EVENT_HANDLER — to register fast event callbacks (timing/interrupt-like behavior)
  - FOREACH_BIT — bit iteration helper
  - target — (target-specific hooks for scheduling/notifications)
  - pega_handle_pcode_ucode_queue — queue handling for pcode ucode transactions
  - get_max_num_lps_in_ccp — to determine local processor counts for CP/CCP mapping
  - FOREACH_BIT_64 — 64-bit bit iteration helper used by callers
  - get_coremask_by_ccp_id — map CCP ids to core masks
  - arm_timer — to schedule timers (rearm/act2 etc.)

Implementation / Usage Notes
- The header (pega.h) exposes both set_*/get_* mailbox-style command interfaces as well as read-accessor functions for PEGA override values (per-domain), PCPS/PDPS table accessors, and pending-mask manipulation APIs.
- The core runtime path is organized around a central handler (pega_handler) that higher-level callers (fid_to_flat_lp_id and friends) use to perform pcode-driven power-management operations. The handler coordinates command parsing, table updates, scheduling and completion.
- Overrides are provided for multiple resource domains (IA / atom / GT / media / ring / pcps) and must be maintained consistently across callers. The header makes each override accessible via a dedicated accessor, minimizing coupling.

If you need a focused diagram for a particular command flow (for example: how a set_pega_cmdX call becomes a pstate change and timer rearm), tell me which command number and I can produce that detailed sequence using the available call edges.