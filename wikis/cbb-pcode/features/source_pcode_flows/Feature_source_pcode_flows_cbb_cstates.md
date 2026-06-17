Feature: source_pcode_flows_cbb_cstates
======================================

Feature Name
------------
CBB C-state Finite State Machine (CbbCstateFsm)

Feature Description
-------------------
This cluster implements the coherent bus bridge (CBB) C-state entry/exit finite state machine used by platform microcode (P-code) to sequence power-down of CPU complex resources. It coordinates many fine-grained hardware steps required to safely put parts of the core / ring / fabric into low-power C-states (C0→C3/C6/Cx variants), including blocking interfaces, draining buses, managing clocks and power rails, enforcing timeouts and abort rules, and communicating with the CCP manager for shared resources (CFC/clock/power).

Problems solved:
- Provides a deterministic, auditable sequence to transition CPU/ring resources into low power while avoiding deadlocks and respecting hardware constraints.
- Centralizes abort handling and limit resolution so the kernel and other P-code clients can request or interrupt C-state entry safely.
- Encapsulates multiple resource-specific sub-state machines (cores, ring, fast C3 path, SNCU, SPK, UCIe D2D, etc.) into a single FSM framework that can be registered, run, and reset.

Key Classes and Functions
-------------------------

- CbbCstateFsm (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.h:38)
  - Defines the FSM structure and state enumeration for the CBB C-state manager. Contains per-state handlers and the transaction mapping used by the runtime engine.

- post_reset_init (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.h:24)
  - Initialization hook invoked after system reset to populate/initialize the FSM's internal state and handler bindings.

- register_transactions (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.h:25)
  - Registers the per-state handler functions and transaction table used by the FSM runtime loop.

- reset_triggered (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.h:33)
  - Helper to determine whether an ADR / system reset has been triggered that should affect FSM behavior (used in abort/early-exit logic).

- cbb_cstate_fsm_tx (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.cpp:80)
  - Implements the FSM transaction loop executed to run a single C-state transition. Handles driving state transitions, invoking state handlers, checking aborts/timeouts, and signalling completion back to the kernel.

- check_ring_max_ratio_set_cbb_qactive_tx (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.h:39)
  - Transaction helper used during limit resolution and ring workpoint negotiation (ensures ring ratio / Q-active constraints are satisfied before progressing).

- resolve_cbb_cstate_limits (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.h:41)
  - Resolves effective limits and configuration for the requested C-state transition (e.g., which sub-states must be executed, skip/force flags). Orchestrates checks such as whether aborts are allowed and whether ring maximum ratios or other constraints block the requested state.

- check_aborts (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.h:43)
  - Centralized abort-check logic invoked by the FSM and state handlers to determine if the transition must be aborted due to new requests, resets, or active domain requests.

State handler entry points (sub-state machines)
- run (source/pcode/flows/cbb_cstates/cbb_cstate_handle_c0.cpp:16)
  - Handles the idle-on-C0 path. Validates IMH requests, checks blocking conditions, applies workarounds, and decides whether to advance toward C6/C deeper states or abort.

- run (source/pcode/flows/cbb_cstates/cbb_cstate_handle_cores.cpp:16)
  - Core stop state machine. Stops CPU cores, manages per-core timers and abort conditions, and coordinates shutdown of shared clock/power through CCP manager.

- run (source/pcode/flows/cbb_cstates/cbb_cstate_handle_ring_wp.cpp:18)
  - Handles workpoint programming for putting the ring into C3. Manages draining/blocking of CCF, sets C3 workpoint, and watches for timeouts.

- run (source/pcode/flows/cbb_cstates/cbb_cstate_handle_ring_fast_c3.cpp:15)
  - Fast-path sequence for entering a "Hold Ring Fast C3" state. Issues commands to CCFPMA, waits for stop acknowledgements, and handles low-latency sleep entry.

- run (source/pcode/flows/cbb_cstates/cbb_cstate_handle_sncu.cpp:14)
  - SNCU (shared L3 / coherence unit) blocking handler. Sends block commands, waits for resource stop indicators, and validates sleep-level responses or timeouts.

- run (source/pcode/flows/cbb_cstates/cbb_cstate_handle_spk.cpp:18)
  - SPK block handler. Sequences blocking of ONDD/SPK interfaces, monitors busy lines, and applies timeouts / abort handling.

- run (source/pcode/flows/cbb_cstates/cbb_cstate_handle_ucie_d2d.cpp:26)
  - UCIe Die-to-Die (D2D) low-power entry handler. Stops DVP UCLK, moves the ring to Low Frequency Mode (LFM), and coordinates D2D link power-down.

Local Interactions
------------------
All intra-cluster control is driven by resolve_cbb_cstate_limits and the FSM transaction runner. The resolve/verification step invokes multiple checks and per-state routines to decide and implement the requested C-state.

(approximate call graph)

sequenceDiagram
    participant Resolver as resolve_cbb_cstate_limits
    participant Enter as on_enter_transition (inferred)
    participant Run as run (state handlers)
    participant Exit as on_exit_transition (inferred)
    participant Abort as check_aborts
    participant IsAbort as is_abort_allowed (inferred)
    participant Skip as get_skip_state (inferred)
    participant CheckRing as check_ring_max_ratio_set_cbb_qactive
    participant FSM as CbbCstateFsm
    participant Init as post_reset_init
    participant Reg as register_transactions
    participant Tx as cbb_cstate_fsm_tx
    participant Reset as reset_triggered
    Resolver->>Enter: call on_enter_transition
    Resolver->>Run: call run (state handlers)
    Resolver->>Exit: call on_exit_transition
    Resolver->>Abort: call check_aborts
    Resolver->>IsAbort: call is_abort_allowed
    Resolver->>Skip: call get_skip_state
    Resolver->>CheckRing: call check_ring_max_ratio_set_cbb_qactive
    Resolver->>FSM: access FSM / configuration
    Resolver->>Init: use post_reset_init
    Resolver->>Reg: use register_transactions
    Resolver->>Tx: invoke cbb_cstate_fsm_tx
    Resolver->>Reset: query reset_triggered
    Resolver-->>Resolver: may re-evaluate limits / recurse (self)
    Note right of Resolver: (calls shown are from provided intra-cluster edges; labeled "inferred" for helpers where original edges implied presence)

Notes on the diagram:
- The edges above reflect the provided intra-cluster call relationships (resolve_cbb_cstate_limits → …). Individual state handlers (run) are invoked by the FSM/transaction runner during processing. Several helper calls (on_enter_transition, on_exit_transition, is_abort_allowed, get_skip_state) are inferred from the resolution/transaction workflow but were listed as targets of resolve_cbb_cstate_limits in the call edges.

External Dependencies
---------------------
External callers into this cluster (who invoke the FSM / transaction entry points):
- accept_no_wait
- peci_block_unblock_cbbc
- is_in_hold_ring_fast_c3
- accept
- is_in_c0
- wait_qstate
- is_ring_ratio_req_blocked
- adr_reset_triggered
- FOREACH_BITU_CSM
- reset_triggered

External routines / services that this cluster calls:
- q_chan_start_resource_blocking
- disarm
- force_fast_c3_enable_hsd_13012647571
- get_resolved_core_arat_ttt_tsc
- start_resource_non_blocking
- pkgc_send_lfm_workpoint_direct_commit_non_blocking
- get_is_any_domain_active_request
- is_pkgs_in_progress
- write
- sample_tsc

Practical notes
---------------
- The FSM is sensitive to timing and to "abort" conditions coming from other domains; proper operation depends on callers honoring the protocol (e.g., not issuing conflicting requests while a transition is active).
- The cluster centralizes hardware-specific sequences; when modifying or adding state handlers, ensure they follow the FSM conventions (enter/run/exit, clearly report completed/aborted/timeouts).
- resolve_cbb_cstate_limits is the canonical place where negotiated limits, skip flags, and special fast-paths (e.g., fast C3) are decided before the runtime transaction is launched.

See Also
--------
- source/pcode/flows/cbb_cstates/cbb_cstate_fsm.cpp — transaction loop and FSM runtime.
- Per-resource handlers in source/pcode/flows/cbb_cstates/* — concrete sequences for cores, ring, SNCU, SPK, UCIe D2D, etc.