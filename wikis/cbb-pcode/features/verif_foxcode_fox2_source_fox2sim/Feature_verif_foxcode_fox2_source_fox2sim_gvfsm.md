Feature Name
- verif_foxcode_fox2_source_fox2sim_gvfsm — GVFSM / DVFS control and adapter layer for Fox2 simulation

Feature Description
- This cluster implements the GVFSM (global DVFS finite state machine) and per-domain DVFS adapters used by the Fox2 simulator to manage Dynamic Voltage and Frequency Scaling (DVFS). It provides:
  - detection and staging of workpoint (TV/CV/P-state/C-state) changes,
  - construction and encoding of hardware commands for multiple domains (IA/CCP/CCF/GT/etc.),
  - a cooperative fiber-based runtime that sequences DVFS work (entry/exit of C-states, P-state transitions, voltage ramps),
  - coordination with IP adapters and license/power modules to perform legal transitions and wait for acknowledgements.
- The feature solves safe, ordered, and spec-compliant DVFS transitions in simulation, ensuring hardware register semantics, inter-domain constraints and handshakes are respected while enabling testbenches to assert and inspect DVFS behaviour.

Key Classes and Functions
- DVFS_FSM_State (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm_states.h:17)
  - Abstract base-class interface for a DVFS FSM state. Concrete state classes implement the sequencing of operations required for power-management transitions (voltage ramp, hardware commands, handshake waits).
- run_state (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm_states.h:19)
  - Virtual/state API method declared on DVFS_FSM_State used to run a state; concrete implementations perform the state's actions.
- get_state_name (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm_states.h:21)
  - Utility to return a human-readable name for a state (used for logging/diagnostics).
- run (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm_states.h:27)
  - Concrete orchestration entry points for the state classes; coordinates per-state execution steps.
- gt_cmd_build (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_adapter.cpp:333)
  - Builds and encodes a GT-domain DVFS command by analyzing changes in C-states and P-states; validates frequency ratios, slice configurations and legal state transitions; returns command bitmask/encoding for issuance.
- gt_run_cmd (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_adapter.cpp:473)
  - Executes the GT command built by gt_cmd_build: handles entering/exiting C-states, P-state transitions, coordinates voltage ramping, issues hardware commands and waits for acknowledgements.
- ccps_cmd_build (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_adapter.cpp:50)
  - Builds a CCP (Compute Module) command bitmask by comparing current vs target ratios and C-states and encoding required transitions for compute domains.
- ccf_cmd_build (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_adapter.cpp:209)
  - Constructs a CCF command (ring/uncore domain) based on ring ratio and C-state changes; encodes phase transitions and target voltage/frequency settings.
- run_busy_handle_fiber (verif/foxcode/fox2/source/fox2sim/gvfsm/gvfsm.cpp:90)
  - The main GVFSM fiber loop: waits for RUN_BUSY signal to initiate DVFS transition sequences, samples RV→TV registers, triggers all DVFS FSMs to process pending transitions, and deasserts busy when complete.
- is_idle (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm.h:24)
  - Query whether the DVFS FSM instance is idle (no pending transitions); used by orchestrators to determine when work is complete.
- get_domain_name (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm.h:25)
  - Returns the textual domain name (IA/CCF/MLC/GT/etc.) for an FSM instance — used in logging and domain-specific handling.
- get_domain_id (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm.h:26)
  - Returns the domain id used for indexing domain-state structures and adapters.
- is_tv_same_as_tv_ip_and_cv_update_wp_status (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm.cpp:209)
  - Compares TV, TV_IP and CV registers for several domains and updates the DVFS workpoint change status register indicating whether a change is pending or already applied.
- copy_tv_to_tv_ip (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm.cpp:273)
  - Copies current TV register values into TV_IP shadow registers to stage a transition for IA/CCF/MLC/D2D_UCIE domains.
- set_tv_pending (verif/foxcode/fox2/source/fox2sim/gvfsm/dvfs_fsm.h:28)
  - Marks TV as pending and performs bookkeeping so FSMs will process the change on the next RUN_BUSY cycle.

Local Interactions
- The cluster is organized around two major interaction groups:
  1) GVFSM runtime and state machines that sample, mark and trigger domain FSMs (trigger_all_dvfs_fsms_tv_pending, sample_rv_to_tv, run_busy_handle_fiber, gvfsm_is_busy_handle_fiber).
  2) DVFS Adapter / command issuance that builds commands and issues them to hardware/emulated modules (issue_cmd_and_wait, ccps_cmd_build, ccf_cmd_build, gt_cmd_build, gt_run_cmd, ccps_run_cmd, ccf_run_cmd, issue_voltage_cmd_and_wait).
- Primary call relationships (derived from the intra-cluster call edges):
  - trigger_all_dvfs_fsms_tv_pending → {DVFS_FSM, init, get_dvfs_fsm, dvfs_fsm_ip_mask_update_fiber, dvfs_allow_wp_change_req_update_fiber, run_busy_handle_fiber, gvfsm_is_busy_handle_fiber, sample_rv_to_tv, PL4_Licenser}  
    (these arrows indicate the orchestration logic that triggers the per-domain FSMs and related update fibers).
  - run_busy_handle_fiber → (samples RV→TV and triggers per-domain FSMs) (inferred, unverified)
  - issue_cmd_and_wait → {DVFS_Adapter, signal_main_fiber, dvfs_adapter_main_fiber, ccps_cmd_build, ccps_run_cmd, single_ccp_run, ccf_cmd_build, ccf_run_cmd, is_gt_dual_freq_enabled, gt_cmd_build, gt_run_cmd, issue_voltage_cmd_and_wait}  
    (the adapter's synchronized command issuance path builds commands and calls domain-specific run functions, coordinating voltage commands and waiting for completion).
  - issue_cmd_and_wait ↔ signal_main_fiber / dvfs_adapter_main_fiber  
    (synchronization between the command-issuing fiber and the main GVFSM fiber).
- (approximate call graph)
  - Mermaid sequence diagram (approximate call graph)
    - Participants: trigger_all_dvfs_fsms_tv_pending, sample_rv_to_tv, run_busy_handle_fiber, DVFS_FSM, issue_cmd_and_wait, ccps_cmd_build, ccf_cmd_build, gt_cmd_build, gt_run_cmd, issue_voltage_cmd_and_wait
    - Diagram (conceptual, only shows relationships present in provided call edges):
      trigger_all_dvfs_fsms_tv_pending->sample_rv_to_tv: invoke
      trigger_all_dvfs_fsms_tv_pending->run_busy_handle_fiber: schedule/start
      run_busy_handle_fiber->DVFS_FSM: trigger per-domain FSMs
      DVFS_FSM->issue_cmd_and_wait: request command issuance (inferred, unverified)
      issue_cmd_and_wait->ccps_cmd_build: build CCP command
      issue_cmd_and_wait->ccf_cmd_build: build CCF command
      issue_cmd_and_wait->gt_cmd_build: build GT command
      issue_cmd_and_wait->gt_run_cmd: execute GT command
      issue_cmd_and_wait->issue_voltage_cmd_and_wait: coordinate voltage ramping and waits
- Notes:
  - The diagram is approximate and focuses on the high-level sequencing: sampling RV→TV, marking TV pending, triggering per-domain FSMs, and issuing domain-specific commands via the DVFS adapter.
  - Several helper fibers (dvfs_fsm_ip_mask_update_fiber, dvfs_allow_wp_change_req_update_fiber) and licensing steps (PL4_Licenser) are triggered by the top-level orchestration; these perform concurrent bookkeeping and gating of workpoints.

External Dependencies
- External callers into this cluster (entry points)
  - init — initialization of the GVFSM/DVFS subsystem; sets up fibers and state.
  - run, run_state, set_next_state — state machine control and transitions (invoked by testbench or framework to step the FSM).
  - copy_tv_to_tv_ip — used by external flows to stage TV→TV_IP changes.
  - is_idle — used by external test/control logic to determine whether FSMs are quiet.
  - run_busy_handle_fiber — the GVFSM main fiber is driven from the environment when RUN_BUSY conditions are simulated.
- External modules/functions this cluster calls
  - ComputeModule — to translate CCP logical→physical id mappings and to interact with compute hardware model.
  - PowerModule / PL4_Licenser — for power licensing and gating behaviour required for legal transitions.
  - wait_value_match_blocking_with_due_time, wait_for_signal, wait_bit_fall_blocking — synchronization primitives used by FSM states and adapter code to block/wait for hardware conditions or simulated timeouts.
  - set_physical_license_and_wait — to request/obtain power licenses before performing a transition.
  - ccp_logical_to_physical — mapping utilities for CCP domain operations.
  - run — external run helpers invoked by some adapter/state code (entry/exit semantics).
  - VERIFY_THAT — test verification/assertion helpers used by this cluster to make test-time checks.
- Observability / testbench hooks
  - The cluster exposes and inspects TV/CV/TV_IP registers and workpoint change status registers and is intended to be exercised by testbenches that drive RV/TV/RUN_BUSY signals and then assert the expected register states and events (acknowledgements from the emulated hardware).
- Summary of responsibilities vs external world:
  - This cluster implements internal DVFS sequencing logic and issues hardware-level commands, but relies on external power/license modules and synchronization primitives to ensure that commands are legal and wait-for-completion semantics are honored. External test code and framework functions initialize and invoke the fibers/state transitions and query liveness/idle state.

