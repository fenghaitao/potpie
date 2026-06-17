Feature Name
- verif_foxcode_fox2_source_fox2sim_ospm — OSPM (Operating System Power Management) simulation and agent framework

Feature Description
- This cluster implements a simulated Operating System Power Management (OSPM) layer inside the fox2sim verification environment. It provides:
  - Continuous fibers that model CPU P-state and C-state behavior, including evaluation loops and enforcement of timing restrictions.
  - Agent command parsing and execution for IA threads and GT (graphics) agents to configure C-states, P-states, HWP/turbo and thread/GT performance knobs.
  - Wake/wakeup logic that models device/thread/GT wake requests and measures wakeup latency against QoS thresholds.
  - An autoscaling P-state algorithm modeled after Linux heuristics plus several policy modes (ROCKET, SINGLE, IDEAL) and token-based policy consumption for coordinated decisions.
  - Utilities to block/unblock threads using simulated MWAIT behavior, issue wake requests, and manage stress modes (randomized or storm-mode C-state transitions).
- Problem solved: provides a realistic, configurable OSPM model for verifying power-management interactions, wake-latency behavior, and dynamic frequency/power policies in simulation, enabling functional and performance-oriented checks of firmware/agent code that relies on OS power management semantics.

Key Classes and Functions
- OsPm (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:42)
  - Constructor for the OsPm power-management agent. Initializes P-state ratios from fuses (Pn, P1, P0) and spawns the P-state and C-state fibers.
- agent_do_command (verif/foxcode/fox2/source/fox2sim/ospm/ospm_ia.cpp:56)
  - IA agent command parser/executor. Handles C-state configuration, HWP/turbo toggles, and per-thread performance settings by writing into microcode/registers.
- agent_do_command (verif/foxcode/fox2/source/fox2sim/ospm/ospm_gt.cpp:26)
  - GT-focused agent command handler. Parses commands to control GT C-states and configure slices/subslices/resource allocation for GT power/performance simulation.
- process_agent_do_command (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:82)
  - Central dispatcher for agent commands that affect cluster-wide C/P-state modes and configuration. Validates parameters and updates mode registers.
- cstates_fiber (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:305)
  - Fiber loop that manages C-state transitions for a core/thread. Supports modes: null, active (C0), explicit Cx transitions, randomized transitions, and storm (stress) mode. Coordinates MWAIT/MWAIT-like blocking behavior and wake handling.
- pstates_fiber (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:235)
  - Fiber loop that manages P-state decisions and applies frequency ratio changes continuously. Observes current mode, computes target ratios, and triggers ratio set operations and related waits/timing.
- wake_thread_blocking (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:137)
  - Blocking wake routine that wakes a sleeping core/thread/GT and measures wakeup latency. Enforces QoS timing constraints and accumulates statistics for validation.
- pst_auto_linux_alg (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:418)
  - Implements Linux-like auto P-state adjustment using measured C0 residency as a workload indicator; computes workload factor and invokes policy adjustments.
- pst_auto_linux_alg_policy (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:462)
  - Concrete policy implementations for adjusting P-states: ROCKET (jump to extreme), SINGLE (step), IDEAL (proportional). Supports token avoidance and smoothing behaviors.
- set (verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp:513)
  - Parses and configures P-state auto-management parameters from textual commands: C0 residency thresholds, evaluation interval, policy selection and validation.
- cstates_fiber / pstates_fiber / pst_auto_linux_alg / pst_auto_linux_alg_policy (verif/foxcode/fox2/source/fox2sim/ospm/ospm.h:54..58)
  - Header declarations describing the fiber interfaces, enums (modes), and helper APIs (MWAIT, blocking/wakeup helpers) used across the implementation.

Local Interactions
- This cluster is organized around two main continuous fibers (cstates_fiber and pstates_fiber) and a policy token consumer (consume_policy_token). The local call relationships of importance (approximate and inferred where noted) are:
  - set_ratio_request → issue_mwait_nonblock (x2) (inferred, unverified: different callers)
  - set_ratio_request → time_to_xtal_clock
  - set_ratio_request → set_arat_ttt
  - set_ratio_request → ospm_agent_name
  - set_ratio_request → get_core_id
  - set_ratio_request → get_thread_id
  - set_ratio_request → get_name
  - set_ratio_request → get_curr_state
  - set_ratio_request → issue_wakeup_request
  - set_ratio_request → wait_till_awake_blocking
  - set_ratio_request → wait_till_tcx_blocking
  - set_ratio_request → wait_till_good_time_for_ospm_blocking
  - set_ratio_request → get_tc0_time_total_sec
  - consume_policy_token → OsPm
  - consume_policy_token → process_agent_do_command
  - consume_policy_token → issue_mwait_nonblock
  - consume_policy_token → wake_thread_blocking
  - consume_policy_token → issue_mwait_blocking
  - consume_policy_token → pstates_fiber
  - consume_policy_token → cstates_fiber
  - consume_policy_token → pst_auto_linux_alg
  - consume_policy_token → pst_auto_linux_alg_policy
  - consume_policy_token → calc_average_c0_residency_since_last_call
  - consume_policy_token → set
  - consume_policy_token → set_default
  - consume_policy_token → consume_policy_token (recursive)
  - consume_policy_token → cstates_fiber

(approximate call graph)
- Mermaid sequence diagram (approximate call graph):
  - Note: nodes are functions/modules; arrows indicate calls observed in the provided call edges.
  - sequenceDiagram
    participant set_ratio_request
    participant consume_policy_token
    participant pstates_fiber
    participant cstates_fiber
    participant OsPm
    participant process_agent_do_command
    participant wake_thread_blocking
    participant issue_mwait_nonblock
    participant pst_auto_linux_alg
    participant pst_auto_linux_alg_policy

    set_ratio_request->>issue_mwait_nonblock: call
    set_ratio_request->>time_to_xtal_clock: call (inferred)
    set_ratio_request->>set_arat_ttt: call (inferred)
    set_ratio_request->>ospm_agent_name: call (inferred)
    set_ratio_request->>get_core_id: call (inferred)
    set_ratio_request->>get_thread_id: call (inferred)
    set_ratio_request->>get_name: call (inferred)
    set_ratio_request->>get_curr_state: call (inferred)
    set_ratio_request->>issue_wakeup_request: call (inferred)
    set_ratio_request->>wait_till_awake_blocking: call (inferred)
    set_ratio_request->>wait_till_tcx_blocking: call (inferred)
    set_ratio_request->>wait_till_good_time_for_ospm_blocking: call (inferred)
    set_ratio_request->>get_tc0_time_total_sec: call (inferred)

    consume_policy_token->>OsPm: call
    consume_policy_token->>process_agent_do_command: call
    consume_policy_token->>issue_mwait_nonblock: call
    consume_policy_token->>wake_thread_blocking: call
    consume_policy_token->>issue_mwait_blocking: call
    consume_policy_token->>pstates_fiber: call
    consume_policy_token->>cstates_fiber: call
    consume_policy_token->>pst_auto_linux_alg: call
    consume_policy_token->>pst_auto_linux_alg_policy: call
    consume_policy_token->>consume_policy_token: recursive call

- Behavioral notes:
  - set_ratio_request is a hot path that coordinates ratio-setting, criteria checks, and may issue blocking/non-blocking MWAIT or wake requests to apply frequency changes.
  - consume_policy_token is a coordinator for policy-driven actions; it can invoke both fibers and the Linux-like autoscaler and may recursively consume/propagate tokens to effect multi-stage decisions.
  - The two fibers (cstates_fiber and pstates_fiber) operate continuously and are the primary actors that sample the simulated hardware state, invoke policy routines, and call wake/block helpers.

External Dependencies
- External callers into this cluster (functions/components that invoke code here):
  - get_tc0_time_total_sec
  - get_thread_id
  - issue_wakeup_request
  - get_core_id
  - set_ratio_request
  - wait_till_tcx_blocking
  - agent_do_command (external agent dispatchers may call into cluster-level handlers)
  - get_name
  - issue_mwait_nonblock
  - wait_till_good_time_for_ospm_blocking
- External functions / services this cluster calls (outbound dependencies):
  - MyBaseException (error/exception type)
  - consume_simtime_t_token (simulation-time token consumption)
  - parse_workload_type (workload parsing used by autoscaler)
  - consume_text_token (command parsing helpers)
  - VERIFY_THAT (assert/check helper for validations)
  - issue_mwait_nonblock (MWAIT issuing helper — also used internally)
  - create_reg64_from_hi_and_lo (register packing helper)
  - wait_till_awake_blocking (blocking wake wait)
  - target (target/hardware model interface)
  - wait_till_tcx_blocking (timing/clock crossing wait)
- Files of interest:
  - verif/foxcode/fox2/source/fox2sim/ospm/ospm.cpp
  - verif/foxcode/fox2/source/fox2sim/ospm/ospm.h
  - verif/foxcode/fox2/source/fox2sim/ospm/ospm_ia.cpp
  - verif/foxcode/fox2/source/fox2sim/ospm/ospm_gt.cpp

Notes / Usage Tips
- Use the agent_do_command handlers to drive agent-level power configuration in test scenarios (IA vs GT have separate handlers).
- Adjust set(...) parameters to configure auto P-state evaluation intervals and thresholds for C0-residency-driven scaling.
- The wake_thread_blocking routine both models latency and acts as a checkpoint for QoS validations — it is commonly used in wake-up timing tests.
- The autoscaler supports multiple policies; choose ROCKET for extreme test cases, SINGLE for fine-grained ramps, and IDEAL for proportional/fair behavior.

This page documents the OSPM simulation feature and the main code paths used to exercise CPU/GT power management, wake handling, and P/C-state autoscaling in fox2sim.