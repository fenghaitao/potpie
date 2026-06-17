Feature Name
- Source Pcode Slow Limits (module::source/pcode/flows/slow_limits)

Feature Description
- Implements slow-timescale power/thermal limit calculation and enforcement for the CPU ring interconnect and per-CCP (Core Complex Pair) domains. This feature collects slow telemetry (temperatures, PEM/PMIC excursions, fuses), computes throttling decisions via PID and EWMA logic, resolves fast and slow limits (RAPL, PROCHOT, PMAX, SIMPL), applies cross-throttling between neighbors, programs hardware registers, and raises Out‑Of‑Spec (OOS) notifications when maximum throttling is required under over-temperature conditions.
- Problem solved:
  - Prevent thermal runaway of shared ring/SoC interconnect and CCPs by converting sensor/telemetry inputs into safe dynamic frequency/power limits.
  - Coordinate multiple throttling sources (thermal PID, PROCHOT, PMAX/SIMPL, PEM excursions) into coherent per-CCP and fabric limits, including correct reason/tracking masks and hysteresis.
  - Maintain stability via EWMA smoothing, hysteresis, and per-domain PID control while exposing fast-event hooks for p-state/workpoint recalculation.

Key Classes and Functions
- Emttm (source/pcode/flows/slow_limits/emttm.cpp:52)
  - Constructor: initializes EMTTM state (hysteresis, OOS counters, PID parameters), configures default calibration, and prepares the ring-domain PID controller.
- init (source/pcode/flows/slow_limits/emttm.cpp:78)
  - Module init: reads fused thermal throttle limits for SST/PP levels, configures neighbor mapping for cross-throttle logic, and restores any persisted state required for ring/CCP limits.
- sampler_tx (source/pcode/flows/slow_limits/emttm.cpp:108)
  - Periodic sampler: reads temperatures from Ring, UCIe, INF, SoC sensors; updates enable/disable gating via configuration and fuses; computes neighbor cross-throttle request masks; prepares inputs for limit calculation.
- FOREACH_BIT_CSM (source/pcode/flows/slow_limits/emttm.cpp:126)
  - Helper invoked by sampler: iterates CCP bits to compute per-CCP neighbor masks, identify which neighbors influence a CCP, and consolidate max temperatures per domain.
- calc_limit_tx (source/pcode/flows/slow_limits/emttm.cpp:157)
  - Ring PID limit computation: uses temperature error (vs effective Tjmax) to compute a PID-driven throttle target for the ring interconnect; applies hysteresis and determines whether cross-domain throttling is required.
- calc_ccp_limit_tx (source/pcode/flows/slow_limits/emttm.cpp:208)
  - Per-CCP thermal limit logic: calculates and applies thermal limits for each CCP, implements cross-throttle behavior based on ring temperature and neighboring CCP requests, and programs hardware registers where applicable.
- commit_tx (source/pcode/flows/slow_limits/emttm.cpp:324)
  - Commit stage: writes computed limits to system state and hardware, updates limit masks, and manages OOS notification logic when maximum throttling persists while temperature exceeds effective Tjmax.
- update_effective_tj_max (source/pcode/flows/slow_limits/emttm.cpp:365)
  - Computes effective Tjmax: factors in C1E state, MSR settings, and SST (Speed Select Technology) configuration to derive the temperature threshold used by PID/hysteresis.
- resolve_fast_limits_tx (source/pcode/flows/slow_limits/fast_limits.cpp:119)
  - Fast-limit resolution: clips the final fast limit to the minimum among prochot, hard PMAX, soft PMAX, and SIMPL limits; updates wire/reason masks and triggers fast-event signals for p-state/workpoint recalculation as needed.
- init (source/pcode/flows/slow_limits/fast_limits.cpp:149)
  - Fast-limits init: restores state after firmware updates, sets default fabric and cdyn limits from fuses, and configures hardware to disable/enable Fast RAPL as required.
- clip_to (source/pcode/flows/slow_limits/fast_limits.h:99)
  - Utility to clip current frequency/power limits to a given ceiling and update reason masks describing the most restrictive source.
- update_pem_masks (source/pcode/flows/slow_limits/pem_telemetry.cpp:49)
  - Builds PEM excursion masks: compares slow/fast power limits (RAPL, PROCHOT, PMAX, SIMPL) against the FET ratio per enabled CCP and marks mask bits when excursions are exceeded.
- fet_ratio (source/pcode/flows/slow_limits/pem_telemetry.cpp:58)
  - Computes FET-ratio comparisons: iterates enabled CCPs, compares limits against the FET ratio, updates the PEM excursion mask, and prepares an EWMA calculation mask for the next cycle.
- static_assert_pem_status_bit_layout_check (source/pcode/flows/slow_limits/pem_telemetry.cpp:135)
  - Compile-time check: validates bit-field layout consistency between IO and telemetry PEM status structures to avoid mismatches.
- calculate_ewma_and_update_masks_and_counters_tx (source/pcode/flows/slow_limits/pem_telemetry.cpp:192)
  - EWMA and counter updates: computes EWMA for pending PEM limit reasons, updates counters and status masks for active excursions, and bounds calculations per transaction to limit work per cycle.

Local Interactions
- Major intra-cluster call relationships (based on observed call edges):
  - pem_telemetry_finalize_tx -> get_prochot_limits (inferred, unverified)
  - pem_telemetry_finalize_tx -> get_soft_pmax_limits (inferred, unverified)
  - pem_telemetry_finalize_tx -> get_hard_pmax_limits (inferred, unverified)
  - pem_telemetry_finalize_tx -> get_simpl_limits (inferred, unverified)
  - pem_telemetry_finalize_tx -> REGISTER_FAST_EVENT_HANDLER (observed)
  - pem_telemetry_finalize_tx -> sample_tpmi_pem_control (observed)
  - pem_telemetry_finalize_tx -> update_pem_masks (observed)
  - pem_telemetry_finalize_tx -> fet_ratio (observed)
  - pem_telemetry_finalize_tx -> static_assert_pem_status_bit_layout_check (observed)
  - pem_telemetry_finalize_tx -> update_pem_status (observed)
  - pem_telemetry_finalize_tx -> os_req_reset_pem_status_tx (observed)
  - pem_telemetry_finalize_tx -> prepare_pem_variables_tx (observed)
  - pem_telemetry_finalize_tx -> calculate_ewma_and_update_masks_and_counters_tx (observed)
  - pem_telemetry_finalize_tx -> FOREACH_BITU_CSM (observed)
  - pre_fw_update_halt -> prochot_req_tx (observed)
  - pre_fw_update_halt -> soft_pmax_req_tx (observed)
  - pre_fw_update_halt -> hard_pmax_req_tx (observed)
  - pre_fw_update_halt -> resolve_fast_limits_tx (observed)
  - pre_fw_update_halt -> update (inferred, unverified)
  - pre_fw_update_halt -> clip_to (observed)
  - pre_fw_update_halt -> handle_hpm_msg (inferred, unverified)
  - pre_fw_update_halt -> CAST_FAST_LIMIT_REASON (inferred, unverified)

(approximate call graph)
Note: only relationships present in the supplied call edges are shown as observed; other plausible interactions are labeled "(inferred, unverified)".

sequenceDiagram
  autonumber
  participant PEM_F as pem_telemetry_finalize_tx
  participant UP as update_pem_masks
  participant FR as fet_ratio
  participant STATIC as static_assert_pem_status_bit_layout_check
  participant EWMA as calculate_ewma_and_update_masks_and_counters_tx
  participant SAMPLE as sample_tpmi_pem_control
  participant FORE as FOREACH_BITU_CSM
  participant PRE as pre_fw_update_halt
  participant PRO as prochot_req_tx
  participant SOFT as soft_pmax_req_tx
  participant HARD as hard_pmax_req_tx
  participant RES as resolve_fast_limits_tx
  participant CLIP as clip_to

  PEM_F->>UP: update_pem_masks (observed)
  PEM_F->>FR: fet_ratio (observed)
  PEM_F->>STATIC: static_assert_pem_status_bit_layout_check (observed)
  PEM_F->>EWMA: calculate_ewma_and_update_masks_and_counters_tx (observed)
  PEM_F->>SAMPLE: sample_tpmi_pem_control (observed)
  PEM_F->>FORE: FOREACH_BITU_CSM (observed)
  PRE->>PRO: prochot_req_tx (observed)
  PRE->>SOFT: soft_pmax_req_tx (observed)
  PRE->>HARD: hard_pmax_req_tx (observed)
  PRE->>RES: resolve_fast_limits_tx (observed)
  PRE->>CLIP: clip_to (observed)

External Dependencies
- External callers into this cluster (entry points)
  - get_eff_tj_max
  - init (module init entry)
  - pre_fw_update_halt (fast-limit pre-update flow)
  - REGISTER_FAST_EVENT_HANDLER (fast-event integration)
  - FOREACH_BIT (bit-iteration helpers)
  - clip_to (public utility)
  - get_fused_tj_max
  - get_prochot_mask
  - set_simpl_limit
  - FOREACH_BITU_CSM

- External calls made by this cluster
  - signal_event — triggers fast or p-state/workpoint recalculation on limit changes
  - reset — clear counters/limits on certain conditions (inferred use)
  - get_is_planar — topology query used by cross-throttle neighbor mapping (inferred)
  - get_CLR_minmax_temp / maxT — sensor/range utilities for temperature handling
  - write — hardware register writes for limit programming and PEM/fast-limit actions
  - init — may call into other subsystems for telemetry/hardware setup
  - round_hysteresis — helper to apply hysteresis rounding to PID outputs
  - sample_tsc — time source for EWMA/PID scheduling

Operational Notes and Design Highlights
- Two-timescale design:
  - Slow path (this cluster): handles thermal PID for ring and per-CCP thermal limits, EWMA of PEM reasons, and slow telemetry sampling. Works on a periodic TX sampler tick (sampler_tx).
  - Fast path (other clusters/event handlers): handles immediate prochot/fast-PMAX events; this cluster integrates with fast event registration and resolves final fast limits (resolve_fast_limits_tx).
- Reason tracking and masks:
  - Limits are always annotated with "reason" masks identifying the limiting source (prochot, PMAX hard/soft, SIMPL, thermal PID, PEM excursion). clip_to and resolve_fast_limits_tx maintain and propagate these masks.
- Cross-throttle behavior:
  - calc_ccp_limit_tx and related FOREACH_BIT helpers compute neighbor influence masks. When the ring or a neighbor CCP is hot, neighboring CCPs may be instructed to clamp to a lower limit to protect a shared interconnect.
- Safety:
  - commit_tx will generate OOS notifications when maximum throttling is required and temperature exceeds effective Tjmax. update_effective_tj_max includes fuse/MSR/SST offsets so the PID threshold matches platform configuration.
- PEM telemetry and EWMA:
  - update_pem_masks and fet_ratio detect power excursions relative to FET ratio per CCP. EWMA smoothing (calculate_ewma_and_update_masks_and_counters_tx) prevents oscillatory mask flipping and bounds per-tick work.

See Also
- fast_limits.* for fast-limit resolution and interaction with pre_fw_update_halt.
- pem_telemetry.* for PEM-specific status, masks, and EWMA processing.
- emttm.* for ring PID and CCP thermal management logic.