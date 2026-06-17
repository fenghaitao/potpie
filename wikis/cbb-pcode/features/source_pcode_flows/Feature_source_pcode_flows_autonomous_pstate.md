Feature Name
- Autonomous P‑state (CCP) — per‑core autonomous performance state selection and EPP grouping

Feature Description
- This cluster implements the backend logic for Autonomous P‑state (APS) management on a per‑core basis. It ingests per‑core telemetry (residency / utilization), computes per‑core performance descriptors and candidate frequency/ratio values, groups cores by Energy Performance Preference (EPP), applies smoothing and shaping, and drives the selection/publishing of CCP (Collaborative Core Power) ratios and BIOS configuration updates. The code solves the problem of coordinating autonomous frequency targets across cores while respecting per‑core EPP hints, smoothing transitions to avoid oscillation, and exposing transactions for residency calculation, ratio selection, and configuration updates.

Key Classes and Functions
- OneCoreAutonomousDesc / calc_core_desc (source/pcode/flows/autonomous_pstate/autonomous_pstate_helper.h:115)
  - Defines the OneCoreAutonomousDesc class that calculates per‑core performance descriptors (ratio candidates, residency and utilization tracking) and coordinates calculation of ratio selection inputs.
- OneCoreAutonomousDesc implementation / calc_ratio (source/pcode/flows/autonomous_pstate/autonomous_pstate_helper.h:117)
  - Implementation details for OneCoreAutonomousDesc: constructors, comparison operators and private state used to compute core descriptors and residency/utilization based metrics.
- Grouping & smoothing helpers / do_lookup_table_epp_bycore (source/pcode/flows/autonomous_pstate/autonomous_pstate_helper.h:129)
  - Declares the GroupRatioByEpp helper (grouping candidate ratios by EPP) and EppSmoothing (applies smoothing algorithms to EPP transitions over time).
- Linear EPP→ratio helper / get_ratio_from_linear_epp_target_equation (source/pcode/flows/autonomous_pstate/autonomous_pstate_helper.h:140)
  - Encodes the equation/lookup to convert a linearized EPP target to a frequency/ratio candidate.
- AutonomousPstate class interface / get_ccp_aps_ratio (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:73)
  - Declares the private interface of AutonomousPstate, including transaction methods used by the APS logic.
- AutonomousPstate state helpers / get_changed_ratio_ccp_mask (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:81)
  - Internal helpers and state members for tracking which CCP ratios changed, configuration values and per‑core tables that drive transitions.
- EPP smoothing accessor / get_ccp_smooth_epp (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:83)
  - Provides access to EPP smoothing state and utilities.
- Transaction registration / register_transactions (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:87)
  - Registers the APS transactions with the pcode transaction framework (entry points for residency, selection, publishing).
- Ratio target equations and data structures / get_ratio_from_linear_epp_target_equation (source/pcode/flows/autonomous_pstate/autonomous_pstate_helper.h:140)
  - (Also listed above) Data structures and math for producing candidate ratios given an EPP target.
- Core residency transaction / calc_core_residency_tx (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:98)
  - Transaction that computes per‑core residency and updates per‑core descriptors.
- Core ratio selection transaction / core_ratio_select_tx (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:107)
  - Chooses the CCP ratio per core (or per group) based on descriptors, EPP, smoothing and grouping logic.
- Configuration update transaction / update_configuration_tx (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:122)
  - Applies BIOS/configuration updates required when APS-driven targets change.
- Publish transaction / publish_tx (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:132)
  - Publishes the selected autonomous ratios to CCP consumers and triggers any following actions.
- Pre‑grouping & group selection transactions / pre_grouping_tx, find_ratios_grouped_by_epp_tx (source/pcode/flows/autonomous_pstate/autonomous_pstate.h:139, :150)
  - Logic that groups cores by EPP and selects group leaders/representative ratios.
- Dynamic Energy Control shaping / DEC_t (source/pcode/flows/autonomous_pstate/dynamic_eff_control.cpp:11)
  - Constructor for DEC_t which initializes shaping tables used for different workload types (sustain, video, battery life, etc.). Used to shape final ratio selection decisions.

Local Interactions
- The cluster is organized around a small set of high‑level transactions (residency, selection, publish) and a set of helpers that compute per‑core descriptors, group cores by EPP, and smooth transitions.

(approximate call graph)
- The following sequence diagram shows the main intra‑cluster caller relationships derived from the local call edges. Calls shown are those present in the provided call graph; any relationships not listed in the original call edges have been marked "(inferred, unverified)".

```mermaid
sequenceDiagram
  autonote over clip_upto_max: entry often used by APS flows
  clip_upto_max->>get_smooth_epp: request smooth EPP (seen)
  clip_upto_max->>init_autonomous_desc_core_table: init per-core table (seen)
  clip_upto_max->>init_ratio_table: init ratio table (seen)
  clip_upto_max->>cur_changed_ratio_ccp_mask: check changed mask (seen)
  clip_upto_max->>calc_core_desc: compute core descriptors (seen)
  clip_upto_max->>calc_ratio: compute/compare ratio candidates (seen)
  clip_upto_max->>do_lookup_table_epp_bycore: group ratios by EPP (seen)
  clip_upto_max->>get_ratio_from_linear_epp_target_equation: convert EPP->ratio (seen)
  clip_upto_max->>update_leader: update group leader (inferred, unverified)
  clip_upto_max->>group_ratio_table: group ratio table (inferred, unverified)
  clip_upto_max->>update_next_epp_index: advance EPP index (inferred, unverified)
  clip_upto_max->>get_core_epp: read core EPP hint (seen)
  clip_upto_max->>clip_upto_max: (self-call / repeated invocation) (seen)

  get_changed_ratio_ccp_mask->>AutonomousPstate: read APS instance state (seen)
  get_changed_ratio_ccp_mask->>register_transactions: ensure txs registered (seen)
  get_changed_ratio_ccp_mask->>get_smooth_epp: query smoothing state (seen)
  get_changed_ratio_ccp_mask->>update_configuration_tx: request config updates (seen)
  get_changed_ratio_ccp_mask->>calc_core_residency_tx: trigger residency tx (seen)
  get_changed_ratio_ccp_mask->>core_ratio_select_tx: trigger selection tx (seen)
  get_changed_ratio_ccp_mask->>publish_ratios_grouped_by_epp_tx: trigger publish (seen)
  get_changed_ratio_ccp_mask->>get_ccp_aps_ratio: read APS ratio for CCP (seen)
  get_changed_ratio_ccp_mask->>FOREACH_BITU: iterate cores (seen)
  get_changed_ratio_ccp_mask->>get_changed_ratio_ccp_mask: (self-query) (seen)
```

Notes on flow:
- clip_upto_max appears to be a frequently used helper that drives calculations and calls into most of the helper functions (get_smooth_epp, init tables, calc_core_desc/calc_ratio, grouping and EPP→ratio conversions).
- get_changed_ratio_ccp_mask is the orchestrator that decides whether to run/resubmit APS transactions: it interacts with the AutonomousPstate object, triggers transactions (residency → selection → publish), asks for smoothing state and registers transactions if needed.
- The helper classes (OneCoreAutonomousDesc, GroupRatioByEpp, EppSmoothing) are used during calc_core_desc / do_lookup_table_epp_bycore / get_ratio_from_linear_epp_target_equation to produce candidate ratios and groupings.

External Dependencies
- Incoming callers (external entry points into this cluster)
  - get_core_epp
  - core_ratio_select_tx (also listed as entry point in system)
  - get_ccp_aps_ratio
  - calc_core_desc
  - cur_changed_ratio_ccp_mask
  - calc_ratio
  - AutonomousPstate (constructor/instance entry)
  - FOREACH_BITU
  - get_changed_ratio_ccp_mask
  - init_autonomous_desc_core_table

- External functions/utilities that this cluster calls
  - result (external result handling)
  - operator (C++ operator overloads used across files)
  - uint_round (utility for integer rounding)
  - read_from_ccpid (read CCP id/config helper)
  - rhs (right‑hand side utility/operator)
  - REGISTER_SLOW_EVENT_HANDLER (registration macro for slow events)
  - FOREACH_BIT (bitmask iteration helper)
  - get_coremask_by_ccp_id (map CCP id → coremask)
  - tstb (test/trace helpers)
  - get_data_low (data access helper)

Implementation notes / design concerns
- The code separates per‑core descriptor computation (OneCoreAutonomousDesc) from grouping/smoothing and from the transaction orchestration in AutonomousPstate. This separation simplifies unit testing of descriptor math (EPP→ratio conversion) and of smoothing/grouping policies.
- EPP smoothing and DEC shaping tables exist to avoid rapid oscillation and to bias ratio selection for different workload types (video, battery, sustain, idle).
- The register_transactions / transaction methods (calc_core_residency_tx, core_ratio_select_tx, publish_tx, update_configuration_tx) provide the integration points that the broader system uses to trigger APS behavior on a schedule or in response to events.

If you need a navigable index of the source files and the exact lines referenced for each function/class above, I can expand this page to include short code snippets and cross‑references.