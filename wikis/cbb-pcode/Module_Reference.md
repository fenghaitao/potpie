Module Reference
===============

This page documents the primary modules in the codebase, grouped logically. For each module you will find:
- Purpose — short description and a representative file path.
- Internal Structure — key classes, functions and important implementation notes.
- External Dependencies — other modules this module imports or relies on.
- Exported APIs — the public interfaces and functions it exposes.

Notes:
- File paths shown are representative implementation files mentioned in the catalog.
- Key members listed are highlights, not exhaustive.

Core Drivers
------------

### source/pcode/drivers (ccp_manager.h / ccp_manager.cpp)
- Purpose
  - Manages CCP (Core Complex Pair) / CCP-related hardware bring-up, per‑CCP configuration, core masks, and platform policy. Representative files: source/pcode/drivers/ccp_manager.h, source/pcode/drivers/ccp_manager.cpp.
- Internal Structure
  - Core configuration routines: bigcore_configuration, core_configuration — set up core straps, BIST, boot ratios and telemetry.
  - Mask and topology utilities: get_physical_coremask_by_ccp_id, preq_resolve_ccp_mask, preq_resolve_per_ccp, get_die_config_all_ccp_mask.
  - Transaction/registration plumbing: register_transactions, start_resource / start_resource_non_blocking.
  - Helpers for power policy and FIVR: get_ps, set_bios_override_ratio, is_fivr_initialized, update_tv_cv.
- External Dependencies
  - source/backup, source/pcode/config, source/pcode/coverage, source/pcode/crashlog, drivers/ring, drivers/sa, flows/autonomous_pstate (and its tests).
- Exported APIs
  - get_global_ee_policy, get_first_bootable_core, get_ps, set_bios_override_ratio, get_physical_coremask_by_ccp_id, register_transactions, preq_resolve_ccp_mask, preq_resolve_per_ccp, get_die_config_all_ccp_mask, plus headers like source/pcode/drivers/ucie.h and resetbus_interface.h.

### source/pcode/drivers/ring (pcode_lut_config_c.cpp, ring_domain.cpp)
- Purpose
  - Implements coherent fabric / ring configuration, LUT/ring control and scalability, ring electrical modeling and ring‑domain workpoints. Representative: source/pcode/drivers/ring/pcode_lut_config_c.cpp, ring_domain.cpp.
- Internal Structure
  - LUT computations: f_LUT_Calc and f_CORE_LUT_Calc implement ring LUT configuration per slice.
  - Scalability & initialization: init_ring_scalability_ccf_cbo_registers and broadcast_to_response_table functions initialize slice-level response tables and masks.
  - Electrical modeling: compute_electricals, apply_tq_max_delta_v and related electrical computations.
  - BIST and booting support: llc_bist, collect_bist_result, issue_boot_workpoint.
- External Dependencies
  - source/backup, source/pcode/config, source/pcode/coverage, drivers (general), ring/scalability, flows/autonomous_pstate, flows/cbb_cstates.
- Exported APIs
  - update_domain_electricals, apply_tq_max_delta_v, ring_elc_floor_tx, get_power_state, register_transactions, handle_ccf_dvfs_done_tx, and includes ring scalability headers.

### source/pcode/drivers/sa (memory_subsystem.cpp)
- Purpose
  - Implements the System Agent (SA) memory subsystem: QCLK training, memory workpoints, voltage/ration management and memory HW commit flows. Representative: source/pcode/drivers/sa/memory_subsystem.cpp.
- Internal Structure
  - QCLK and trained points: store_trained_qclk_points_from_memory and set_qclk_point.
  - Workpoint commit: workpoint_commit_to_hw handles voltage/ratio/gear programming with workarounds.
  - Telemetry and BP handling: handle_memss_bp and fuse overrides: sa_qclk_volt_fuse_override.
  - Metrics and sampling: sample_mc_pkg_and_sr_counters_and_calculate_delta and related utilities.
- External Dependencies
  - source/backup, coverage, drivers/ring, flows/workpoint_calc, flows/dfx_flows.
- Exported APIs
  - calc_delta_pkg_mc_c0, sample_mc_pkg_and_sr_counters_and_calculate_delta, get_num_qclk_points, is_qclk_point_valid, reset_mem_switch_bw_deltas, distribute_capid, set_rfi_excluded_by_qclk_point, register_transactions.

Verification & Simulation (fox2sim and related)
-----------------------------------------------

These modules contain the simulation harness, fiber (coroutine) library, and behavioral models used for verification.

### verif/foxcode/fox2/source/fox2sim/infra (fiber_lib.h, xint.h, do_parser.cpp)
- Purpose
  - Provides the simulation infra: fibers, scheduling, 4-valued integer (Xint), parser and utility helpers for sim test harness. Representative: verif/.../fiber_lib.h, xint.h, do_parser.cpp.
- Internal Structure
  - Xint class with validity mask and arithmetic/bitwise ops: valid_mask, invalidate, setValue, hasValue.
  - Fiber primitives, scheduling utilities: timed operations, next_pending_time, simtime conversion.
  - DO parser handlers: handle_CONFIG for test config and environment setup.
- External Dependencies
  - source/backup, source/pcode/coverage, drivers, flows/autonomous_pstate (test), etc.
- Exported APIs
  - xh_to_debug_string, signal_at_change, parse, next_pending_time, simtime_t_to_string, dofile_context, set_float_milli, timedout, prompt_for_COUT_stream, maybe_has_listeners, consume_check_with_tolerance_string_expressions, etc.

### verif/foxcode/fox2/source/fox2sim (cpu_hub.h and register mailboxes)
- Purpose
  - Top-level simulation hub: manages agents, CPU hub register mailboxes and global fast-path register aggregation. Representative: verif/.../cpu_hub.h, cpu_hub_register_mailboxes.cpp.
- Internal Structure
  - Mailbox/agent registry and mailbox registration: register_mailboxes.
  - Fast-path aggregation and event propagation: aggregate_all_bits and various fibers for mailbox bridging.
  - Utilities to respond to forced power requests and coordinate agents.
- External Dependencies
  - source/pcode modules (drivers, ring, sa), flows.
- Exported APIs
  - get_registered_agents, respond_to_forced_pwr_requests, get_data_low, max, incDDRCounters, and many mailbox/agent helpers.

### verif/foxcode/fox2/source/fox2sim/punit (punit_memory_handler.h, punit_var_as_register.cpp)
- Purpose
  - PUnit simulation environment: transaction handler, variable registration, memory access simulation and PUnit-specific services. Representative: verif/.../punit_memory_handler.h.
- Internal Structure
  - PUnitMemoryHandler class and helpers: handle_dram_access, clear_tx_execution, clear_is_executing.
  - Utilities to map variables from microcode to registers and to initialize var lists from files: init_var_list_from_file.
  - Tracing and tx breakpoint support: setup_trace, errors_monitoring_fiber.
- External Dependencies
  - source/pcode coverage & drivers, flows.
- Exported APIs
  - print_raw_dram_access, get_tx_stats_vec_x, init_symbol_names_from_file, set_interrupt, start_reset_sequence_function, init, and punit headers.

GVFSM / DVFS Simulation
-----------------------

### verif/simics_ext/ptl-punit-fox2/punit-gvfsm (punit-dvfs-fsms.cpp)
- Purpose
  - DVFS FSMs and adapters used in PUnit/GV FSM simulation: state machines for voltage/frequency transitions. Representative: punit-dvfs-fsms.cpp/h.
- Internal Structure
  - FSM base classes & runners: spawn_fsm_fiber, DVFS_FSM_State, run_state.
  - Helpers for copying TV/RV values, command building: copy_rv_to_tv, copy_tv_to_tv_ip.
  - Transition utilities: need_to_wait_prep_done, need_to_wait_unprep_done, req_wait_pmax, etc.
- External Dependencies
  - source/pcode drivers & flows, dfx_flows, promote_demote.
- Exported APIs
  - go_incgb, req_wait_pmax, valid_ccf_changes, need_to_wait_unprep_done, c_state_from_to, check_stage_done, trigger_cep_up, reset_type, send_target_gt2, init, etc.

### verif/simics_ext/ptl-punit-fox2 (punit-boot-fsm.h, punit-fastpath.cpp)
- Purpose
  - PUnit boot FSMs and fast-path handlers. Coordinates CCP resolved core status, boot sequences and mailbox handling in sim. Representative: punit-boot-fsm.h.
- Internal Structure
  - Fibers to monitor CCP states and update fastpath registers: ccp_resolved_core_status_fiber.
  - Boot FSM registration and HAPs: init setups spawning fibers.
  - Fast-path registers/watches for reset & DFX features.
- External Dependencies
  - source/pcode drivers, ring, sa, flows including dfx_flows.
- Exported APIs
  - deassert_srfsm_side_rst, raise_d2d_noc_sb_qreqn, setup_cluster_prewake, gt_pmsb_block_interface_fiber, block_unblock_fiber, gt_p_req_fiber, process_ungate_req, signal_reset_done, etc.

Utilities & Kernel
------------------

### source/pcode/utils (telem_reg_access.h, bit_operation.h)
- Purpose
  - Low-level utilities: bit operations, register helpers, telemetry register access and conversion helpers. Representative: source/pcode/utils/telem_reg_access.h, bit_operation.h.
- Internal Structure
  - Bit ops: tstb, setb, clrb, clrmask, ffsb — find/set/clear/consume bit utilities.
  - Register helpers: Register64, IO wrappers, conversions to frequency, init_from_fuses, round_hysteresis.
  - Telemetry register access logic for reading/writing indexed registers: write_with_desc, read_portid_override.
- External Dependencies
  - source/backup, coverage, drivers, flows.
- Exported APIs
  - Register64, min, write_with_desc, extract_half_word, read_portid_override, set_bit, read_portid_override_for_lp_no_mca, to_frequency, init_from_fuses, write_to_index_xtal, setByte, cfsb, set, round_hysteresis, basic_assertions header links.

### source/pcode/kernel (registry.h, tsc.h, fastpath_event_desc.h)
- Purpose
  - Kernel-level services used by firmware: event registry, scheduler primitives, clock/TSC management and fast-path descriptors. Representative: source/pcode/kernel/registry.h.
- Internal Structure
  - Registry and event handling: get_registry, signal_event, get_next_transaction.
  - Clock conversions & management: get_xtal_freq_in_tenth_mhz, resolve_xtal_freq, xtal_to_usec, tsc_to_msec.
  - Fastpath description generation and mapping: io_fastpath_global_bit, io_header_2nd_level, fastpaths_to_events_map.
- External Dependencies
  - source/pcode/config, coverage, drivers, flows/autonomous_pstate.
- Exported APIs
  - get_registry, post_reset_init, SbAccessRegisters, enable_u2p_interrupt, get_event_payload, get_exception_pc, sec_duration_to_tsc, get_next_transaction, scheduler headers.

Mailbox & Communications
------------------------

### source/pcode/mailbox (ucode_mbx.cpp, mailbox.h)
- Purpose
  - Mailbox command handling between PCode and external entities (BIOS, PECI, UCODE), command dispatcher and adapters. Representative: source/pcode/mailbox/ucode_mbx.cpp, mailbox.h.
- Internal Structure
  - Mailbox class, CommandHandler functor and B2P adapter conversion: command_routine, operator() implementations.
  - Specific commands and handlers: peci_mbx, crashdump_cmd, read/write MSR helpers.
  - Fast-path mailbox handling and blocking/non-blocking dispatch: mailbox_fp_handler, drop_non_blocking_mailbox.
- External Dependencies
  - config, coverage, crashlog, drivers, flows/autonomous_pstate, cbb_cstates.
- Exported APIs
  - send_interrupt_to_core, peci_rdiacoremsr_reply, get_read_write_msr_data_low, align_mmio_offset_and_byte_enable, peci_cross_pkgc_checker, cmd_interface, tstb_busy_mask, read_mailbox_register, illegal_subcmd, mailbox_fp_handler, drop_non_blocking_mailbox, get_production_lock_status, init, other mailbox helpers.

Reset & Bring-up
----------------

### source/pcode/reset (reset.cpp and pnp perf files)
- Purpose
  - Implements multi-phase reset and bring-up logic: Phase 2+ reset sequences, ring reset deassertion, fuse & topology distribution and post-reset configuration. Representative: source/pcode/reset/reset.cpp.
- Internal Structure
  - Reset phases: execute_phase2, and helper routines for distributing fuses/config to NCUs: distribute_fuses_and_config_to_ncu.
  - Ring & PLL handling: deassert_ring_reset with PLL/voltage workarounds, coupling IA and CCF GVFSMs.
  - PnP perf updates for CCF and D2D units: write_ccf_pnp_perf_crs_updates, write_d2d_pnp_perf_crs_updates.
- External Dependencies
  - config, coverage, crashlog, drivers, ring, sa, flows.
- Exported APIs
  - set_pmsb_shafts_isolation, unblock_punit_thermal, resolve_ip_enabled_disabled, tsc_sync, activate_reset_fsm_blocking, reset_pd_fuse_infra, get_reset_phase_2_completed, is_phase4_reset_done, give_fabrics_resource_to_sncu, update_spk2cfi_route, wait_for_fbreak_top_fuse_override, check_part_binding, give_ccf_resource_to_sncu.

Crashlog & Diagnostics
----------------------

### source/pcode/crashlog (crashlog_agent_tracker.cpp, crashlog.cpp)
- Purpose
  - Crash log collection framework: recipe-driven collection, transactors for different agents, tracker management and storage. Representative: source/pcode/crashlog/crashlog_agent_tracker.cpp and crashlog.cpp.
- Internal Structure
  - Agent instruction execution and record collection: ExecuteInstr, CollectRegisters.
  - Tracker support: CrashLogAgent_TrackerSanitizeEntry, GetTrackerTypeInfo and tracker transactors.
  - Request handler and trigger path: crashlog_req_handler_tx, trigger_crashlog.
  - Storage and retrieval: CrashLogAgent_Append, read recipe and stream transactor implementations.
- External Dependencies
  - config, coverage, crashlog tests, drivers, flows.
- Exported APIs
  - xtor_cfg_host, xtor_cfg_iosf_sb, xtor_cfg_dummy, write_pete_storage, CrashLogAgent_Append, CrashLogAgent_GetSocketID, find_failing_ccp, CrashLogAgent_TrackerTransactor, CrashLogAgent_MMIOTransactor, CrashLogAgent_ReadRecipe, post_reset_init.

Power, Workpoint & HPM
----------------------

### source/pcode/flows/workpoint_calc (workpoint_calc.h / .cpp)
- Purpose
  - Workpoint search and allocation: binary search algorithms and domain power distribution for IA/GT/SA/Ring/ICE, including emergency panic allocations. Representative: source/pcode/flows/workpoint_calc/workpoint_calc.h and .cpp.
- Internal Structure
  - Workpoint data types: ice_logical_wp_t, memory_ss_logical_wp_t, sa_workpoint_t, systemcache_wp_data_t.
  - Search & allocation routines: ia_binary_search, search_gt_workpoint, get_gt_floor_wp_from_wish_without_adjusting_electricals.
  - Emergency allocations and logging: do_panic_allocation, send_wp_traces, printing helpers in dummy_structs_and_functions.h.
- External Dependencies
  - drivers (ring, sa), crashlog, flows/autonomous_pstate, cbb_cstates.
- Exported APIs
  - get_gt_floor_wp_from_wish_without_adjusting_electricals, get_safe, search_gt_workpoint, ia_binary_search, send_wp_traces, system types and header exports.

### source/pcode/hpm (hpm_hal.h, hpm_api.h)
- Purpose
  - HPM (Hierarchical Power Management) message handling, encoding/decoding and message lifecycle management. Representative: source/pcode/hpm/hpm_hal.h and hpm_api.h.
- Internal Structure
  - HPM_MSG base and derived structs: HPM_MSG, HPM_MSG_CREDIT_RTN_t, message send/consume/validate operations.
  - Handler registration and message entry/credit flow: init_blocking and message field read/write helpers.
- External Dependencies
  - crashlog, drivers, ring, sa, flows.
- Exported APIs
  - wait_agent_id_valid, set_data_high, get_PAYLOAD0, is_opcode_valid, set_consumed, send_data, hpm_msg_in_* handlers (PECi, PMREQ, SAPM, socket_thermal), init_blocking.

Flows (Power/Telemetry/Thermals)
--------------------------------

### source/pcode/flows (dfd_control.h, pstates, telemetry and slow_limits)
- Purpose
  - High-level flow implementations: P-state shaping, telemetry, DFD control, slow/fast thermal limits and platform-level policies. Representative: source/pcode/flows/dfd_control.h and pstates.cpp, telemetry_pd_fivr_energy.h.
- Internal Structure
  - P-state shaping: shape_preq_event_tx applies limits, turbo disable, DFX constraints; iterates CCPs to clip desires.
  - Telemetry & energy: FivrEnergyTelemetry class in telemetry_pd_fivr_energy.h handling energy calculations and telemetry messages.
  - DFD & debug controls: disable_debug_capabilities[_base], issue_ia_cpd and other debug-state handlers.
  - Slow/fast limits: fast_limits calc and sampler functions (in slow_limits module).
- External Dependencies
  - drivers (ring, sa), coverage, crashlog, kernel, mailbox.
- Exported APIs
  - disable_debug_capabilities_base, issue_ia_cpd, get_resolved_ccp_min, SbEntry, register_transactions, disable_debug_capabilities, set_telem_header_guid, fivr_energy_telemetry_mlc_tx, init, post_fw_update_init.

### source/pcode/flows/slow_limits (fast_limits.h and emttm)
- Purpose
  - Implements fast and slow thermal/power limits (PROCHOT, PMAX, RAPL), sampling, and PEM mask updates for cross-throttling decisions. Representative: source/pcode/flows/slow_limits/fast_limits.h.
- Internal Structure
  - Sampler & controller: sampler_tx, calc_limit_tx implements PID-based thermal control for ring.
  - CCP and PEM logic: calc_ccp_limit_tx and update_pem_masks manage per-CCP and package masks.
  - Supporting telemetry & reset: fast_limits_pmax_inst_pwr_send_response_tx, prochot_req_tx.
- External Dependencies
  - coverage, crashlog, drivers, flows/autonomous_pstate, cbb_cstates.
- Exported APIs
  - clip_to, update_pem_masks, get_hard_pmax_mask, fast_limits_pmax_inst_pwr_send_response_tx, calc_ccp_limit_tx, hard_pmax_req_tx, register_transactions.

### source/pcode/flows/thermals (thermal_sampling.h, thermal_report.cpp)
- Purpose
  - Thermal sampling, aggregation and reporting to telemetry and IMH (socket thermal reports). Representative: source/pcode/flows/thermals/thermal_sampling.h.
- Internal Structure
  - Sampling tasks: sample_ccps_temps_tx, sample_clr_and_sa_temps_tx.
  - Report generation: send_updated_report_to_imh, update_ccp_therm_status_tx.
  - Utilities: get_CLR_minmax_temp, get_ALL_CCPS_minmax_temp, get_min_temperature_ccp_id and sensor validity checks.
- External Dependencies
  - coverage, drivers (ring, sa), flows/autonomous_pstate.
- Exported APIs
  - register_transactions, get_CLR_minmax_temp, init, send_updated_report_to_telemetry, send_updated_report_to_imh, report_tx, are_all_sensors_valid.

Communications & MCTP
---------------------

### source/pcode/flows/mctp (mctp.h / mctp.cpp)
- Purpose
  - MCTP packet handling and PECI command translation: packet->command conversion, packet IO access and recovery handlers. Representative: source/pcode/flows/mctp/mctp.h and mctp.cpp.
- Internal Structure
  - Packet parsing: packet2cmd converts MCTP payload to PECI/IO commands with validation.
  - Packet class: MCTPpacket read/write helpers to/from IO registers, and recovery/fallback handlers.
  - Message handling: MCTPmessages class registers transactions and handlers.
- External Dependencies
  - coverage, crashlog, drivers, flows (various).
- Exported APIs
  - get_PECI_WRITE_LENGTH, get_PECI_OPCODE, set_RQ/set_PADLEN, consume, run_peci_cmd, get_PECI_WRITE_32_MMIO_DATA_HIGH, set_32bit_field, get_PECI_MMIO_MESSAGE_TYPE, mctp_recovery_fp_handler_tx, set_TO, get_SOURCE_EID.

Verification Simulation: Compute, Workload, Power Modules
---------------------------------------------------------

### verif/foxcode/fox2/source/fox2sim/compute_modules (compute_module.h / IA/GT)
- Purpose
  - Simulated compute modules: handle mailbox commands, consolidate HWP requests, and compute electrical requests for PCU. Representative: compute_module.h and compute_module_ia.cpp.
- Internal Structure
  - Mailbox command runner: pcode_to_ucode_mbx_run_command_intern_blocking (PEGA/READ/WRITE/HGS handlers).
  - Aggregation fibers: ccp_hwp_req_fiber (HWP consolidation) and electrical_req_fiber for power requests.
  - Estimators and FPS: fps_estimator_fiber, cc/hardware modeling utilities.
- External Dependencies
  - pcode drivers, flows, fox2sim infra and power modules.
- Exported APIs
  - set_max_lp_enable, pcode_ucode_mailbox_wakeup, do_non_tcm_line, warm_reset, pmsb_pma_cr_command_fiber, ia_p1_ratio, ccp_p_req_fiber.

### verif/foxcode/fox2/source/fox2sim/workload (workload_parser.cpp)
- Purpose
  - Workload parsing and scheduling for the simulation harness. Representative: workload_parser.cpp.
- Internal Structure
  - CSV reader and sequencing: reader and do_one_iteration parse workload CSV and schedule blocks.
  - Scaling and synchronization: workload_scaling_func, os_scheduler_fiber and synchronization barriers (VSYNC / non-VSYNC).
- External Dependencies
  - ring, flows, hpm, kernel, mailbox.
- Exported APIs
  - swap_wpcs_head, ospm_agent_command_prefix, workload_scaling_func, is_high_priority_workload, declare_frame_drop, wait_completed_wpcs_all, workload_parse_fiber.

Thermal & Power Module Simulation
---------------------------------

### verif/foxcode/fox2/source/fox2sim/thermal (cptm.h, thermal_sensors.h)
- Purpose
  - Thermal model and sensors for the verification sim: CPTM, thermal coupling, sensor creation and thermal fiber loop. Representative: verif/.../thermal/cptm.h and thermals.cpp.
- Internal Structure
  - Thermal model loop: thermal_model_fiber computes energy generation and inter-module heat transfer.
  - Sensors creation & reporting: create_all_sensors, atom_min_max_calc_and_report_sensors.
  - Coupling initialization: init_thermal_coupling_die, init_thermal_coupling_cptm.
- External Dependencies
  - coverage, drivers, flows/slow_limits.
- Exported APIs
  - get_resistors, find_capacitor_module, get_override_temperature, print_summary_table, cal_to_raw_d, raw_to_cal, create_sensor, is_bypassed.

### verif/foxcode/fox2/source/fox2sim/power_modules (power_modules.h)
- Purpose
  - PowerModule simulation class used by the sim to manage voltage, frequency and thermal power distribution for modules (IA, GT, CLR etc.). Representative: power_modules.h.
- Internal Structure
  - Voltage adaptors and stepper: set_voltage_adaptor, set_module_freq, set_voltage and set_freq logic.
  - Thermal calculations: calc_stress, finalize_pass, module energy transfer utilities.
  - Sensors & agent command handling: add_sensor, agent_do_command.
- External Dependencies
  - source/backup, drivers, unit_test_setup, utils, common metadata and cores.
- Exported APIs
  - set_module_freq, get_die_module_relative_conductivity_weight, die_module enum, module_gt_slice, init_all_modules, get_voltage, finalize_pass, set_voltage, add_sensor.

Other Supporting Modules
------------------------

### source/pcode/unit_test_setup/utils (io_reg_access.h, register.h)
- Purpose
  - Helpers for unit tests to access IO/MMIO registers, read/write helpers and register representations. Representative: source/pcode/unit_test_setup/utils/io_reg_access.h and register.h.
- Internal Structure
  - IO Register classes: IO_Register64, Register32 wrappers with get/set/field helpers.
  - Helpers for bit ops, masked writes and read/write with xtal timing variants.
- External Dependencies
  - coverage, flows/dfx_flows, workpoint_calc, hpm, kernel, mailbox.
- Exported APIs
  - read_io_64b_direct, get_data_low, wait_bit_clear, write_byteen_override, read_from_lpid, clear_bit, data_high, write_byteen_override_xtal, set_field, assign_bit, set_data, get_data64.

### verif/foxcode/fox2/source/fox2sim/svid (svid_block.cpp)
- Purpose
  - SVID (Serial VID) VR simulation: VR stepper, command processing and IMON simulation, used by simulation of voltage regulator behavior. Representative: svid_block.cpp and svid_vr.cpp.
- Internal Structure
  - VR stepper fiber: vr_stepper_fiber handles slew, dwell and settling behavior.
  - Dispatcher and wire issuing fibers: svid_dispatcher_tv_fiber and issue_svid_tv_to_wire_fiber.
  - VR instantiation helpers: create_configurable_platform_vrs, create_svid_vr_with_imon_fiber.
- External Dependencies
  - drivers, pcode/hpm, kernel, mailbox, unit_test_setup utilities.
- Exported APIs
  - report_per_vr_power_W, locate_driving_platform_vr, is_svid_vr_enabled, validate_cv_min_max_with_real_vr, wait_for_svid, create_svid_vr, switch_to_sequencer_fiber, get_tv_request, set_rv_request, get_cv_request_min, v_to_vid.

Miscellaneous
-------------

- source/pcode/flows/cbb_cstates (cbb_cstate_fsm.h)
  - Purpose: CBB-level C-state FSM and handlers for CCX/cluster-level deep power states.
  - Key: cbb_cstate_fsm_tx, per-block run() implementations for cores/ucie/d2d/spk, entry/exit coordination with CCP manager.
  - Exports: check_ring_max_ratio_set_cbb_qactive_tx, get_cbb_cstate_limit, on_enter_transition/on_exit_transition, run, post_reset_init.
  - Depends: drivers, ring, sa, flows.

- source/pcode/mailbox (ucode_mbx.cpp, peci_mbx.cpp)
  - See Mailbox & Communications above for details; mailbox module is central for external control.

- source/pcode/hpm, flows/mctp, flows/thermals, flows/workpoint_calc
  - All are part of power/thermal messaging & control stack; see respective sections.

How to use this reference
-------------------------
- Start with the Core Drivers and Reset modules when changing hardware bring-up or per-CCP initialization logic.
- Use the Workpoint, Flows and HPM sections for power/thermal algorithm changes.
- For verification changes, consult the fox2sim modules (compute_modules, punit, thermal, svid) — these model platform behavior and must match pcode/firmware assumptions.
- Utility modules (utils, kernel, unit_test_setup) provide low-level helpers used across the codebase; modifying them has broad effects.

If you need more detail for a particular file or function (callers, callees, or data structures), say which file or symbol and a deeper dive will be provided.