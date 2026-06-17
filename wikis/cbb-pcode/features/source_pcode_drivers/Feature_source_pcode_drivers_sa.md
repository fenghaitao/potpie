Feature Name
- SA Memory Subsystem QCLK & Power Management (source_pcode_drivers_sa)

Feature Description
- This cluster implements memory-subsystem (MemSS) runtime management for the System Agent (SA) Pcode driver. It reads hardware training results, resolves the memory configuration, maintains QCLK (Queue Clock) operating points, accounts for residency and bandwidth, and commits workpoints (frequency/gear/voltage/power-state) to hardware. The code also implements multiple silicon-specific hardware workarounds (RCOMP/OPPSR mutual-exclusion, PMA/MRC handling, voltage fuse overrides and guardban d adjustments), and collects housekeeping telemetry (EWMA residency, MC/CCE bandwidth deltas, CKE low-power counters).

Key capabilities / problems solved
- Parse trained QCLK frequency/voltage points from HW and populate runtime operating points
- Set and atomically apply QCLK workpoints (ratio/gear/voltage) and write them into hardware
- Manage voltage fuse guardband overrides for identified silicon/test-program families
- Maintain time- and event-based statistics (TSC-based residency per QCLK point, MC/CCE bandwidth deltas, CKE power-down deltas)
- Implement and sequence hardware workarounds needed during training, MRC, or low-power transitions
- Ensure mutual exclusion and safe sequencing between RCOMP and aggressive low-power (OPPSR) modes

Key Classes and Functions
(major entry points and helpers — cited with file and start line)

- store_trained_qclk_points_from_memory (source/pcode/drivers/sa/memory_subsystem.cpp:152)
  - Reads trained QCLK frequency/voltage points from hardware registers and initializes the driver’s workpoint table with training results and applicable spec limits.

- update_tsc_residency_per_qclk_point_tx (source/pcode/drivers/sa/memory_subsystem.cpp:88)
  - Updates residency statistics for QCLK points using EWMA based on sampled TSC deltas.

- set_qclk_point (source/pcode/drivers/sa/memory_subsystem.cpp:316)
  - High-level setter that updates the logical workpoint with frequency ratio, gear and voltage, and drives the FSM to apply or queue the change (including blocking/unblocking and interlocks).

- workpoint_commit_to_hw (source/pcode/drivers/sa/memory_subsystem.cpp:464)
  - Low-level commit that programs HW registers for the selected workpoint (voltage, ratio, gear, power-state), applying RCOMP/workaround sequences and voltage configuration details.

- sa_qclk_volt_fuse_override_hsd_14025269375_13013587419 (source/pcode/drivers/sa/memory_subsystem.cpp:667)
  - Applies guardband voltage offsets based on fuse values, silicon segment and test program family (e.g., +35mV/40mV/80mV) when specific conditions are met.

- apply_memspma_workaround_hsd_13010424570 (source/pcode/drivers/sa/memory_subsystem.cpp:588)
  - Workaround that forces memspma retention cycles when MemSS IPs are observed disabled during transitions.

- check_pma_status_tx (source/pcode/drivers/sa/memory_subsystem.cpp:737)
  - Monitors PMA status to detect MRC start/completion; applies related workarounds and configures system overrides required during memory init.

- resolve_memory_configuration (source/pcode/drivers/sa/memory_subsystem.cpp:973)
  - Reads hardware registers to determine enabled memory controllers/channels, validates supported DDR type and features (IBECC, TME), and computes channel/controller masks.

- sample_mc_bw_counters_and_calculate_delta (source/pcode/drivers/sa/memory_subsystem.cpp:1087)
  - Samples memory-controller bandwidth counters (MC0/MC1), computes deltas from previous samples (parallel reg reads) and updates delta fields.

- sample_mc_cke_power_down_counters_and_calculate_delta (source/pcode/drivers/sa/memory_subsystem.cpp:1178)
  - Samples CKE low-power down counters across ranks and voltage points and computes deltas, applying unit conversions.

- sample_cce_bw_counters_and_calculate_delta (source/pcode/drivers/sa/memory_subsystem.cpp:1264)
  - Samples CCE RX/TX data counts and computes deltas to aggregate total CCE bandwidth usage.

- enable_oppsr_tx (source/pcode/drivers/sa/memory_subsystem.cpp:1429)
  - Evaluates conditions to enable aggressive OPPSR policy (e.g., QCLK at min and idle cores) while observing mutual-exclusion with RCOMP.

- disable_rcomp_and_check_readiness_for_oppsr_enable_hsd_13011934947 (source/pcode/drivers/sa/memory_subsystem.cpp:1496)
  - Implements the RCOMP/OPPSR workaround: disables RCOMP and checks elapsed time to determine safe enablement of OPPSR for LPDDR5.

- compute_mem_phy_and_ddr (source/pcode/drivers/sa/memory_subsystem.cpp:1660)
  - Computes estimated maximum power of Memory PHY and DDR for a selected QCLK point using frequency slopes/offsets and scaling by active channels/ranks.

- handle_memss_bp (source/pcode/drivers/sa/memory_subsystem.cpp:1799)
  - Handles breakpoint-style events in the MemSS for specific HW workarounds, coordinating voltage adjustments, FSM transitions and timing measurements.

Local Interactions
- The cluster has a central orchestrator routine (HSD_22021267660_config_dlvr_go2pg_if_needed_tx — referenced by the local call graph) that drives many of the behaviors below. The following call relationships are present (approximate):

(approximate call graph)
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> resolve_is_enabled
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> register_transactions
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> update_tsc_residency_per_qclk_point_tx
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> distribute_capid
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> store_trained_qclk_points_from_memory
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> set_qclk_point
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> calculate_voltage
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> get_current_voltage
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> handle_workpoint_req_tx
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> workpoint_commit_to_hw
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> set_skip_dvfs_in_wish
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> set_reset_exit_in_rv
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> set_reset_entry_in_rv
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> is_workpoint_applied
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> apply_memspma_workaround_hsd_13010424570
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> apply_pre_mrc_start_ack_workarounds
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> run_unit_condition_hsd_14025269375_13013587419
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> sa_qclk_volt_fuse_override_hsd_14025269375_13013587419
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> check_pma_status_tx
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> get_is_unblocked
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> update_dfx_policy
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> send_non_blocking_sleep_level_request
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> lock_cclk
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> calculate_first_workpoint
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> calculate_last_workpoint
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> get_qclk_point_by_ratio
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> get_qclk_point
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> set_rfi_excluded_by_qclk_point
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> clear_rfi_excluded_all
- HSD_22021267660_config_dlvr_go2pg_if_needed_tx -> set_de_excluded_by_de_bw_demand_MBps

Notes:
- The diagram above is an approximate local call graph centered on the HSD_22021267660_config_dlvr_go2pg_if_needed_tx flow; each arrow corresponds to a reported intra-cluster call edge. Other helper functions inside memory_subsystem.cpp are invoked by these routines but are not exhaustively listed here (inferred, unverified).

External Dependencies
- External APIs / functions called by this cluster:
  - override_fuse
  - get_worst_temps
  - get_data64
  - init
  - write
  - sample_tsc
  - TO_64
  - REGISTER_FAST_EVENT_HANDLER
  - REGISTER_SLOW_EVENT_HANDLER
  - reset_type

- External callers into this cluster (entry points used by other clusters / flows):
  - calculate_voltage
  - get_is_mrc_done
  - resolve_is_enabled
  - init
  - get_ip_temperature
  - calculate_last_workpoint
  - MemorySubSystem (constructor/initializer)
  - get_current_voltage
  - calculate_first_workpoint
  - set_reset_exit_in_rv

Cross-cutting flows
- The cluster is visited by the ADD_HPM_OPCODE_HANDLER cross-cutting flow. The cluster’s state machine, event handlers and the registration of fast/slow event handlers via REGISTER_FAST_EVENT_HANDLER / REGISTER_SLOW_EVENT_HANDLER are critical to integrating MemSS power management into the broader platform HPM/opcode handling.

Operational considerations / implementation notes
- Many routines are tightly coupled to platform hardware registers and silicon workarounds. Sequencing, timing (waits/delays), and mutual-exclusion (e.g., RCOMP vs OPPSR) are critical to correct behavior — changes must respect the documented order of operations and measured timeouts.
- The driver retains historical samples (for bandwidth and CKE counters) and uses EWMA on TSC deltas for smoothing residency metrics — pay attention to sample intervals and overflow handling.
- Voltage fuse override logic applies guardbands conditionally based on test-family and frequency thresholds; these overrides can change the effective operating voltages and therefore affect power/performance decisions.

If you need, I can generate a more detailed sequence diagram showing timing/ordering between set_qclk_point, workpoint_commit_to_hw and the RCOMP/OPPSR handling paths.