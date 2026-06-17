Feature Name
- GFX Power & C-state Management (verif_foxcode_fox2_source_fox2sim_ips)

Feature Description
- This cluster models and verifies Graphics Technology (GT/GFX) power management, frequency scaling, and C-state transitions (RC6/RC6-like) inside the fox2sim IPS (Intel Power Simulator) environment. It implements:
  - Power model recalculation (frequency ratios, IPC/IPS/AR metrics) and propagation to power modules.
  - PLL locking and frequency change flows, including fast GV flows.
  - Blocking and non-blocking C-state entry/exit flows (power gating, wake/sleep coordination).
  - GT configuration hooks to prevent unsafe in-flight changes.
  - A fiber (thread) that drives GT power state transitions in reaction to register signals and wake/sleep requests.
- The feature solves the problem of accurately emulating GPU runtime power-state behavior and its interaction with OS/firmware requests for functional verification and system-level power modeling.

Key Classes and Functions
- GFX_IP (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:34)
  - Constructor that initializes GT hardware parameters (slices, subslices, EUs, thermal sensors), sets up registers and warm-reset state, and registers the component in the simulator.
- agent_reg (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:123)
  - Returns pointers to named registers (slice count, frequency, scalability, etc.) used by external agents and test scenarios.
- power_model_recalc_hook (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:179)
  - Hook that computes PLL locking ratios, derives unslice/slice frequencies, updates internal statistics and requests frequency updates from power modules.
- power_model_recalc (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:236)
  - Performs the comprehensive power-model recalculation: extracts frequency ratios, computes IPC/IPS/AR, models thermal throttling (TT1), updates hardware-status registers and notifies power modules.
- gt_cstate_exit_flow_blocking (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:400)
  - Blocking flow to bring the GT out of a deep C-state: waits for wake, ungates power rails, locks PLLs and restores state/content.
- lock_pll (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:489)
  - Locks the GT PLL to a requested frequency ratio. Supports standard and fast GV flows and triggers associated model updates and waits.
- set_physical_license_and_wait (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:592)
  - Updates the physical GT configuration (license) and applies slice-level power gating and voltage/frequency changes as needed; waits for completion.
- gt_cstate_entry_flow_blocking (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:641)
  - Blocking flow to transition the GT into an RC6-like low-power state: manages wakeup arbitration and signals completion of PG operations.
- gt_config_hook (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:723)
  - Hook run during GT configuration changes to stall or allow transitions depending on the GT’s current state and in-flight changes.
- gt_p24c_mailbox_hook (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:785)
  - Mailbox handler stub for Pcode-to-GuC commands (currently placeholder for mailbox processing during GT power state changes).
- gt_fiber (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:909)
  - Fiber (execution loop) that controls GT power-state progression, handles RC6 entry/exit requests, coordinates power-model recalculation, and responds to register-driven wake/sleep requests.
- issue_mwait_nonblock (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:858)
  - Issues a non-blocking MWAIT-based C-state transition request (C6/CReset), validates conditions and updates core status register.
- wait_till_good_time_for_ospm_blocking (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.cpp:999)
  - Blocks until the GT has been in a stable C0 for a configurable, minimum duration (emulates OS request injection timing).
- agent_do_command (verif/foxcode/fox2/source/fox2sim/ips/display_engine.cpp:88)
  - Display-engine agent command handler used by set_ratio_request and other orchestrators to request actions such as turning displays on/off or resetting PMRSP values.
- get_gt_state (verif/foxcode/fox2/source/fox2sim/ips/gfx_ip.h:73)
  - Header-declared API to query GT state, check functionality, set physical license and obtain media execution cycle counts.

Local Interactions
- The cluster centers around a high-level orchestration function named set_ratio_request (implicit orchestrator; not listed with a file/line here) that connects configuration inputs/agents with the GT power flows and model recalculation. The verified intra-cluster call edges (as provided) show set_ratio_request invoking most of the important flows and helpers:

(approximate call graph)
```mermaid
sequenceDiagram
  participant set_ratio_request
  participant init
  participant agent_do_command
  participant agent_reg
  participant GFX_IP
  participant new_ospm
  participant set_maximal_driver_request
  participant is_functional
  participant set_app_ratio
  participant power_model_recalc_hook
  participant power_model_recalc
  participant ipc_clamping_factor
  participant has_gt_config_change_in_flight
  participant get_gt_state
  participant get_gt_wish_state
  participant issue_wakeup_request
  participant issue_sleep_request
  participant gt_cstate_exit_flow_blocking
  participant linear_random
  participant gt_post_cstate_exit
  participant lock_pll
  participant issue_pg_cmd_and_wait
  participant set_gt_active
  participant pre_cstate_entry_hook
  participant gt_config_keep_at_rc6_emu
  participant set_physical_license_and_wait
  participant gt_cstate_entry_flow_blocking
  participant gt_config_hook

  set_ratio_request->>init: call
  set_ratio_request->>agent_do_command: call
  set_ratio_request->>agent_reg: call
  set_ratio_request->>GFX_IP: call
  set_ratio_request->>new_ospm: call
  set_ratio_request->>set_maximal_driver_request: call
  set_ratio_request->>is_functional: call
  set_ratio_request->>set_app_ratio: call
  set_ratio_request->>power_model_recalc_hook: call
  set_ratio_request->>power_model_recalc: call
  set_ratio_request->>ipc_clamping_factor: call
  set_ratio_request->>has_gt_config_change_in_flight: call
  set_ratio_request->>get_gt_state: call
  set_ratio_request->>get_gt_wish_state: call
  set_ratio_request->>issue_wakeup_request: call
  set_ratio_request->>issue_sleep_request: call
  set_ratio_request->>gt_cstate_exit_flow_blocking: call
  set_ratio_request->>linear_random: call
  set_ratio_request->>gt_post_cstate_exit: call
  set_ratio_request->>lock_pll: call
  set_ratio_request->>issue_pg_cmd_and_wait: call
  set_ratio_request->>set_gt_active: call
  set_ratio_request->>pre_cstate_entry_hook: call
  set_ratio_request->>gt_config_keep_at_rc6_emu: call
  set_ratio_request->>set_physical_license_and_wait: call
  set_ratio_request->>gt_cstate_entry_flow_blocking: call
  set_ratio_request->>gt_config_hook: call
```

Notes on local interactions
- The diagram above reflects only the explicit call edges provided for set_ratio_request. Other relationships (for example, gt_fiber invoking power_model_recalc, or gt_cstate flows calling lock_pll) are described in the function summaries and are present in the code, but are labeled as (inferred, unverified) if not listed in the provided call edges.

External Dependencies
- This cluster depends on (calls out to) several simulator and utility services:
  - PowerModule — to push frequency/power updates after power model recalculation.
  - create_simple_join_regs — for register join/creation helpers.
  - rnd / linear_random — for randomized timing and variability when emulating wake/sleep latencies.
  - reg / agent_reg interfaces — for read/write of hardware-simulated registers.
  - wait_changed_blocking, wait_changed_blocking_with_due_time, wait_till_awake_blocking, wait_till_tcx_blocking — blocking/wait primitives used by C-state flows.
  - clear_on_warm_reset — warm reset handling used in initialization.
  - set_curr_fiber_identity — fiber identification helpers used by gt_fiber.
  - get_ar_scalability, get_ipc — helpers used by the power model computations.
- External callers into this cluster (entry points invoked from other clusters or tests):
  - set_physical_license_and_wait, init, issue_mwait_nonblock, linear_random, get_ipc, wait_till_awake_blocking, wait_till_tcx_blocking, notify, gt_present, create_pcvf_fuse_name
  - These entry points allow other simulator components (OSPM emulation, test harnesses, display engine agents, firmware stubs) to request GT state changes, frequency updates, and to query GT status.

Summary / Usage
- Test writers and verifier components use the set_ratio_request and related agent/reg APIs to drive GT configuration and request frequency or C-state changes. The cluster provides a cycle-accurate behavior model for GT power transitions and exposes hooks for measuring the impact on IPC/IPS/AR and interactions with broader platform power modules. The gt_fiber acts as the central runtime actor ensuring state transitions are sequenced and observable by the rest of the simulator.