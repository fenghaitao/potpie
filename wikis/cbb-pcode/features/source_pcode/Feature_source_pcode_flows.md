# Feature: source_pcode_flows

## Feature Name
P-code Flow Management and Telemetry (source/pcode/flows)

## Feature Description
This cluster implements the P-code level flows that shape, resolve, and transmit power/performance state requests, periodic telemetry aggregation, FIVR energy telemetry, mailbox handling, and capability updates. It centralizes logic for:
- shaping core and ring performance requests (P-states, ring frequencies),
- enforcing platform limits (C-states, DFX freeze, ELC floors, UFS limits, turbo disables),
- aggregating SoC-wide telemetry and sending it to the IMH,
- tracking FIVR energy telemetry and RAPL/HPM limits,
- handling mailbox transactions for PLR/TPMI,
- computing and writing Hardware Performance (HWP) capability registers and notifying on capability changes.

This feature solves the coordination problem between multiple requesters (CCPs/cores/agents), hardware limits, telemetry pipelines, and firmware messaging — ensuring safe, shaped power/perf requests and accurate telemetry export.

## Key Classes and Functions
Each entry cites the source file and the approximate start line.

- update_soc_stats (source/pcode/flows/periodic_statistic_update.cpp:34)  
  Aggregates SoC-level telemetry each periodic tick: active/core counts, scalability ratios, C-state wake events, and constructs/sends IMH telemetry messages.

- shape_preq_event_tx (source/pcode/flows/pstates.cpp:114)  
  Shapes incoming PCPS (performance state) requests: applies frequency limits, C1E timers, turbo-disable logic, DFX freeze constraints, and iterates CCPs to clip/adjust desires before committing shaped requests.

- get_hpm_rapl_perf_limit_fivr_input_voltage (source/pcode/flows/telemetry_pd_fivr_energy.h:17)  
  Declaration for telemetry helpers in the FivrEnergyTelemetry backend: exposes methods and state used to compute HPM/RAPL limits and FIVR input-voltage-related telemetry.

- init (source/pcode/flows/telemetry_pd_fivr_energy.h:19)  
  FivrEnergyTelemetry::init — backend initialization: sets up hardware register mapping, internal buffers, and initial telemetry state for FIVR energy calculations.

- post_fw_update_init (source/pcode/flows/telemetry_pd_fivr_energy.h:22)  
  FivrEnergyTelemetry::post_fw_update_init — re-initialization steps after firmware updates; ensures registers/transactions are valid across firmware changes.

- ring_pstate_event_tx (source/pcode/flows/ring_pstates.cpp:49)  
  Calculates/shapes ring frequency ratio requests based on distress signals, ELC floors, UFS limits; resolves final ratio against hardware limits and signals workpoint calibration.

- probe_mode_run_periodic_tx (source/pcode/flows/probe_mode.cpp:8)  
  Implements periodic transmission logic for the Probe Mode Handler state machine, managing IDLE / WAIT_FOR_PM_QUIESCE / IN_PROGRESS transitions and interacting with HW registers during probing.

- hwp_write_capability (source/pcode/flows/hwp_resolve.cpp:477)  
  Computes and writes HWP capability registers for a given CCP based on resolved ratios and SST status; returns a mask indicating which performance fields changed.

- handle_plr_tpmi_mbx_tx (source/pcode/flows/plr_tpmi_mailbox.cpp:10)  
  TPMI mailbox transaction handler: parses mailbox commands, validates domains/module IDs, executes READ/WRITE on PLR data, and returns status codes to the caller.

- set_new_ccp_request (source/pcode/flows/pstates.h:31)  
  PStates API: apply a new CCP request (min, vote mask, shaped request), update internal vote tracking and request state.

- get_ccp_request (source/pcode/flows/pstates.h:32)  
  Accessors for CCP request details (minimum, vote mask, shaped request) used by shaping/resolution logic.

- update_ccp_request_vote_request (source/pcode/flows/pstates.h:33)  
  Update vote requests and resolve performance metrics for CCPs; hooks used by periodic and event-driven shaping code.

- register_transactions (source/pcode/flows/telemetry_pd_fivr_energy.h:35)  
  Registers telemetry transaction handlers (FivrEnergyTelemetry) mapping to hardware registers and periodic/event hooks.

- get_resolved_ccp_min (source/pcode/flows/pstates.h:35)  
  Accessor for resolved CCP minimum performance and turbo-disable status, used by HWP capability and shaping code.

- hwp_update_capabilities (source/pcode/flows/hwp_resolve.cpp:159)  
  Updates HWP capabilities for enabled CCPs, monitors for significant shifts (highest/guaranteed/minimum excursions) and triggers interrupts or notifications as required.

Notes:
- Several "telemetry_pd_fivr_energy.h" entries are members of the FivrEnergyTelemetry backend; their declarations and lifecycle hooks are grouped above (init, post_fw_update_init, register_transactions, get_hpm_rapl_perf_limit_fivr_input_voltage).
- Pstates-related declarations in pstates.h expose the core shaping/resolution API consumed by shaping flows (shape_preq_event_tx, ring_pstate_event_tx, etc.).

## Local Interactions
This cluster contains a dense intra-cluster call surface. The following call edges are observed in the call graph exported from the codebase. The graph below is approximate and shows the main relationships explicitly listed in the call-edge data. Edges labeled "(inferred, unverified)" are plausible relationships inferred from naming but were not explicitly present in the provided edges list.

(approximate call graph)

mermaid sequenceDiagram
    participant ack_update_complete
    participant FOREACH_BIT
    participant start_table_update
    participant fill_hgs_table
    participant send_hgs_table
    participant table_send_complete
    ack_update_complete->>FOREACH_BIT: calls
    ack_update_complete->>start_table_update: calls
    ack_update_complete->>fill_hgs_table: calls
    ack_update_complete->>send_hgs_table: calls
    ack_update_complete->>table_send_complete: calls
    note right of ack_update_complete: multiple repeated calls/edges in graph

    participant disable_debug_capabilities_base
    participant func_reset_tops_dtf
    participant enable_debug_capabilities_tops
    participant disable_debug_capabilities_tops
    participant set_sb_observers_blocking
    participant enable_debug_capabilities_base
    participant update_spk_hash_adjustment
    participant block_ondd_and_spk_ordered
    participant FOREACH_BIT_2

    disable_debug_capabilities_base->>func_reset_tops_dtf: calls
    disable_debug_capabilities_base->>enable_debug_capabilities_tops: calls
    disable_debug_capabilities_base->>disable_debug_capabilities_tops: calls
    disable_debug_capabilities_base->>set_sb_observers_blocking: calls
    disable_debug_capabilities_base->>enable_debug_capabilities_base: calls
    disable_debug_capabilities_base->>update_spk_hash_adjustment: calls
    disable_debug_capabilities_base->>block_ondd_and_spk_ordered: calls
    disable_debug_capabilities_base->>FOREACH_BIT_2: calls
    note right of disable_debug_capabilities_base: several calls repeated in the edge list

Notes on the local graph:
- ack_update_complete is a hub function that orchestrates table updates: it iterates bitfields (FOREACH_BIT), starts updates, fills HGS (hardware governor/service?) tables, sends them, and signals completion (table_send_complete). The edge list contains repeated edges reflecting multiple bitwise iterations.
- disable_debug_capabilities_base performs a set of debug-capability toggles and coordination steps, calling into top-level enable/disable variants, reset routines, observer/blocking configuration, and hash-adjustment updates.
- The explicit call edges in the source graph are limited to the functions above. Other relationships (for example, between shaping functions like shape_preq_event_tx and pstates helpers, or telemetry flows invoking register_transactions) are expected but labeled as inferred/unverified unless present in the provided edges.

## External Dependencies
This cluster both calls external functions and is called from outside. The following lists the explicit cross-cluster entry/exit points provided.

External callers into this cluster (entry points):
- get_shaped_pstate_request
- force_fast_c3_enable_hsd_13012647571
- enable_debug_capabilities_base
- is_pkgs_in_progress
- now
- init
- get_hpm_rapl_perf_limit_fivr_input_voltage
- pre_fw_update_halt
- REGISTER_FAST_EVENT_HANDLER
- REGISTER_SLOW_EVENT_HANDLER

Cluster calls externally (functions this cluster invokes):
- get_eff_tj_max
- pre_fw_update_halt
- xtal_to_tsc
- get_core_palpha_from_req
- block_punit_pmsb
- get_coremask_by_ccp_id
- tstb
- PORTID
- set_early_misc_shafts_isolation
- set_data64

Additional notes:
- This cluster participates in cross-cutting event registration. It is visited by multiple cross-cutting flows: REGISTER_FAST_EVENT_HANDLER and several REGISTER_SLOW_EVENT_HANDLER registrations; these hooks are how periodic and event-driven shaping/telemetry code is wired into the firmware scheduler.
- FivrEnergyTelemetry has lifecycle hooks (init, post_fw_update_init, register_transactions) and therefore participates in firmware init/firmware-update paths (pre_fw_update_halt / post_fw_update_init).
- HWP capability updates emit interrupts/notifications that upstream consumers rely on; hwp_update_capabilities and hwp_write_capability are therefore important external integration points.

## Key Working Flows (high-level)
- Periodic telemetry aggregation: update_soc_stats aggregates SoC telemetry and sends it to IMH on a periodic tick registered via REGISTER_SLOW_EVENT_HANDLER.
- P-state shaping pipeline: incoming CCP requests are accepted via the PStates API (set_new_ccp_request / update_ccp_request_vote_request). shape_preq_event_tx is invoked to apply all platform limits and resolve the shaped request; resolved values are read via get_resolved_ccp_min / get_ccp_request for other flows (HWP updates, ring shaping).
- Ring shaping: ring_pstate_event_tx applies distress/ELC/UFS constraints, calculates final ring ratio, and triggers workpoint calibration.
- HWP capability management: hwp_update_capabilities evaluates CCPs and writes capability registers with hwp_write_capability; significant shifts cause interrupts to be raised.
- FIVR energy telemetry: FivrEnergyTelemetry (init, post_fw_update_init, register_transactions, get_hpm_rapl_perf_limit_fivr_input_voltage) manages register access, samples energy counters, and exposes derived RAPL/HPM/FIVR inputs for limiters and telemetry exporters.
- Mailbox and PLR access: handle_plr_tpmi_mbx_tx handles TPMI mailbox commands for PLR read/write, enabling external agents to query/modify power-latency tables.

If you need a more detailed per-function call graph (including inferred links between pstates shaping code and HWP/telemetry), I can expand the diagram to include inferred relationships and annotate which edges are unverified.