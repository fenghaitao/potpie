Feature Name
- Core & Thread Power Management and Modeling (verif_foxcode_fox2_source_fox2sim_cores)

Feature Description
- This cluster implements the CPU core and thread-level power, performance and wake/sleep management used by the fox2sim simulator. It provides:
  - Core fiber main loop that drives per-core power states, thread activation/deactivation, and coordination with Global Voltage/Frequency (GVL) decisions.
  - Collaborative Processor Power Control (CPD) entry/exit flows including CPD-GVL and CPD-S1 handling, PLL lock/unlock and warm-reset detection.
  - Core-level C-state (e.g., C6) blocking entry and exit flows that coordinate content save/restore and notify the module/hub of power gating transitions.
  - Thread-level MWAIT and wake handling, including wake timers, C-state voting, and wakeup fee/payment handling.
  - Power-model recalculation: IPC/MIPS/Activity Ratio (AR) estimation, frequency/ratio updates, and hooks to the Power and Compute modules.
  - Helpers for issuing coordinated "wishes" (aggregated thread/core votes) and for locking the PLL at a target ratio.

Why it exists / problem solved
- Models realistic CPU power-management behavior for verification: correct timing and ordering for C-state transitions, coordinated GV/PLL flows, warm-reset cases, thread wake/sleep semantics, and performance/power modeling that depends on frequency and workload. This enables verification of higher-level modules (ComputeModule, PowerModule, OSPM interactions) under realistic timing and policy scenarios.

Key Classes and Functions
- Core (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:45)
  - Core constructor. Initializes core-specific parameters, performance integrators/monitors, registers the core as an agent in the HUB, and sets up global references.
- power_model_recalc (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:138)
  - Recomputes core power/performance metrics (IPC, MIPS, activity ratio) given the current C-state, frequency ratio, and workload characteristics. Updates internal counters and notifies the power/compute modules where required.
- wrap_wait_for_signal_with_trigger_checks (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:278)
  - Wrapper around fiber wait-for-signal that performs diagnostics: captures pre/post values of control registers and state variables to determine what caused the fiber to wake.
- lock_pll (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:248)
  - Simulates locking the PLL at a given target ratio. Handles fast GV flows, updates the core ratio register, and triggers a recalculation of the power model.
- core_fiber (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:337)
  - Main execution loop for the core fiber. Manages global and per-core power states, handles thread activation/deactivation events, coordinates with GVL decisions, and drives blocking/non-blocking flows for C-state transitions.
- cpd_flow (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:561)
  - Manages Collaborative Processor Power Control flows: handles entry/exit for CPD-GVL and CPD-S1, executes PLL locking sequences, coordinates power gating, and detects warm-reset cases to ensure proper recovery.
- issue_coordinated_wish_and_ttt (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:699)
  - Aggregates thread votes (wish states, sub-states) and ARAT TTT targets to form coordinated core-level requests. Updates core registers and signals to the power/OSPM infrastructure.
- core_level_cstate_entry_flow_blocking (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:742)
  - Blocking flow for entering a core-level deep C-state (e.g., C6). Coordinates with threads to save content, waits for content save, handles power gating, and notifies module/hub of transitions.
- core_level_cstate_exit_flow_blocking (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:817)
  - Blocking flow for exiting core-level deep C-state. Negotiates power restore, triggers PLL lock, waits for content restore, and synchronizes with the rest of the system.
- set_core_active (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:513)
  - Updates global active core count and mask on active/inactive transitions. Also updates performance integrators and EMONs tied to core activity.
- deactivate_thread_flow_if_needed (verif/foxcode/fox2/source/fox2sim/cores/thread.cpp:368)
  - Handles deactivation when a thread issues an MWAIT. Determines target C-state, manages C1E voting behavior, and sets/arms wakeup timers as needed.
- activate_thread_flow_if_needed (verif/foxcode/fox2/source/fox2sim/cores/thread.cpp:332)
  - Activates a thread that has been requested to wake. Clears pending MWAIT, updates thread status, requests higher frequency if HWP is enabled, and performs register updates required by wake semantics.
- issue_wakeup_request (verif/foxcode/fox2/source/fox2sim/cores/thread.cpp:122)
  - Processes external wakeup requests: cancels timers, sets thread to active (C0), notifies the core for handling, and triggers frequency votes if required.
- wait_till_awake_blocking (verif/foxcode/fox2/source/fox2sim/cores/thread.cpp:273)
  - Blocking wait helper that ensures a thread is fully awake, handles IPC synchronization, and contains logic to waive certain QoS errors (e.g., related to CPD-S1).
- init (verif/foxcode/fox2/source/fox2sim/cores/thread.h:27)
  - Thread initialization declarations and power/performance model parameter setup. Provides interfaces for issuing non-blocking MWAIT, wake triggers, and AR/QoS tuning.

Local Interactions
- The primary intra-cluster call pattern centers around higher-level power/state flows (core_fiber, cpd_flow, entry/exit flows) invoking or coordinating per-thread actions (activate/deactivate threads), power-model updates and PLL locking.
- The recorded intra-cluster call edges (approximate) show a recurring helper function is_hwp_enabled_autodetect calling multiple thread/core initialization and configuration routines (these edges are taken directly from the call-edge list provided):

(approximate call graph)
```mermaid
sequenceDiagram
  participant is_hwp_enabled_autodetect
  participant init
  participant Thread
  participant get_max_demoted_state
  participant ospm_agent_name
  participant set_ratio_request
  participant IAThread
  participant new_ospm
  participant set_hwp_min
  participant set_hwp_max
  participant set_hwp_desired
  participant set_hwp_epp

  is_hwp_enabled_autodetect->>init: call
  is_hwp_enabled_autodetect->>Thread: call
  is_hwp_enabled_autodetect->>get_max_demoted_state: call
  is_hwp_enabled_autodetect->>ospm_agent_name: call
  is_hwp_enabled_autodetect->>set_ratio_request: call
  is_hwp_enabled_autodetect->>IAThread: call
  is_hwp_enabled_autodetect->>new_ospm: call
  is_hwp_enabled_autodetect->>set_hwp_min: call
  is_hwp_enabled_autodetect->>set_hwp_max: call
  is_hwp_enabled_autodetect->>set_hwp_desired: call
  is_hwp_enabled_autodetect->>set_hwp_epp: call
```

Notes on local interaction claims
- The diagram and the edges above are derived from the provided intra-cluster call list. Other call relationships (e.g., core_fiber -> cpd_flow, core_fiber -> lock_pll, cpd_flow -> power_model_recalc) are semantically expected and described in function comments, but are marked as (inferred, unverified) if not explicitly present in the provided edge list.

External Dependencies
- This cluster is integrated with higher-level modules and utility helpers:
  - Called-by / external entry points into this cluster (examples):
    - init, Thread, issue_mwait_nonblock, linear_random, get_ipc, FOREACH_BIT, wait_till_awake_blocking, warm_reset, get_any_ia_c0_gt_overlap_time_total_sec, get_c0_scalable_clocks_total
    - These external callers invoke thread/core lifecycle and measurement helpers implemented here.
  - Calls / dependencies out of this cluster:
    - ComputeModule — for workload/compute accounting and performance integration.
    - PowerModule — for voltage/frequency/power state transitions and GV/PLL control.
    - is_null, get_bit, clear_on_warm_reset — utility helpers used for state and reset processing.
    - set_curr_fiber_identity — fiber scheduling/tracking helper invoked around waits and context switches.
    - value, get_ar_scalability, pmsb_reg_by_physical_slice, set_decrement — register and scaling helpers used by power-model and TTT/wish computations.
- These external modules and helpers provide the system-level controls (GVL/OSPM interaction, power gating mechanics, global counters) required by the per-core/per-thread logic in this cluster.

Implementation / Verification Notes
- Core and thread flows in this cluster model timing-sensitive behavior (blocking waits, PLL lock delays, content save/restore), so fibers and careful signal-wait diagnostics (wrap_wait_for_signal_with_trigger_checks) are used to make root-cause determination of wake reasons reproducible in verification runs.
- The CPD flow and coordinated-wish aggregation are key to reproducing multi-thread/multi-core interactions that affect global frequency/voltage decisions and must be cross-checked against the ComputeModule/PowerModule behavior during integration testing.
- Warm-reset handling is explicitly present in cpd_flow and other flows — tests covering warm reset during CPD-GVL or CPD-S1 transitions are important verification vectors.

If you want, I can:
- Expand the call graph with inferred internal calls (e.g., show core_fiber → cpd_flow, core_fiber → core_level_cstate_entry_flow_blocking).
- Produce a concise checklist of unit/integration tests to validate the most critical flows (GVL/CPD, C6 entry/exit, PLL lock, wake fee/payment).