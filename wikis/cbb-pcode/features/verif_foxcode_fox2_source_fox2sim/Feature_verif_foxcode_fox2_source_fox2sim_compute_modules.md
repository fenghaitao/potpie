Feature Name
- Compute-module power/performance and GT FPS estimation (verif_foxcode_fox2_source_fox2sim_compute_modules)

Feature Description
- This cluster implements the compute-module (IA cores + GT) power, performance and mailbox handling logic used by the fox2sim simulator. It:
  - Consolidates per-thread and per-core power/performance requests (HWP/CCP paths) and emits coordinated PCU/PCODE requests (P-states, C-states).
  - Monitors and aggregates core activity to resolve electrical requests (P-state power requests) and core sleep-state wishes.
  - Handles PCODE→UCODE mailbox commands targeted at IA cores (power-state transitions, MSR read/write, HGS, wakeups).
  - Runs a GT-side FPS estimator that samples counters across frame boundaries to estimate FT/RT/FPS and drive GT performance requests.
- The codebase solves the simulator problem of converting many fine-grained per-thread/core signals into the module-level control decisions required to emulate real SoC PCU/PCODE behavior, and it provides observability (FPS estimators, RC0/time counters) used by higher-level tests and agents.

Key Classes and Functions
- pcode_to_ucode_mbx_run_command_intern_blocking (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module_ia.cpp:199)
  - Executes specific PCODE→UCODE mailbox commands based on command type (ZERO/wakeup, PEGA power transitions, READ_THREAD_MSR, WRITE_THREAD_MSR, HGS). Implements the actual behavior for mailbox operations.
- pcode_ucode_mailbox_handling (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module_ia.cpp:121)
  - Entry path that receives PCODE→UCODE mailbox commands for a particular core; ensures the target core is awake as necessary and dispatches the mailbox command for execution.
- FOREACH_BIT (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module_ia.cpp:246)
  - Contains the switch/case handling for individual mailbox command types (e.g., PEGA, READ/WRITE_THREAD_MSR, HGS). Performs state transitions and MSR simulation for the commands.
- ccp_hwp_req_fiber (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module.cpp:462)
  - Fiber that consolidates Hardware-Controlled Performance (HWP/CCP) requests from all threads: computes max(min/desired/max) frequencies and min EPP, resolves domain aggregation and arbitration logic.
- electrical_req_fiber (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module.cpp:202)
  - Fiber that monitors per-core activity & resolution registers and emits electrical requests (P-state votes) to the PCU. Aggregates active-domain requests and applies domain-specific rules.
- update_resolved_core_status_fiber (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module.cpp:309)
  - Aggregates/resolves minimum C-state wishes + sub-state across functional cores and updates PCU status registers accordingly; coordinates wake/sleep transitions.
- fps_estimator_fiber (verif/foxcode/fox2/source/fox2sim/compute_modules/gt_driver_hal.cpp:327)
  - Background fiber that continuously samples hardware counters before/after frames and estimates Frame Time (FT), Renderer Time (RT) and Frames Per Second (FPS); drives GT pre-requests and heuristics.
- is_inefficient_operation (verif/foxcode/fox2/source/fox2sim/compute_modules/gt_driver_hal.h:126)
  - Utility declarations to query GT/IA performance counters and determine inefficient operation or overlap conditions (RC0 time, clocks, media cycles, core activity).
- is_frame_in_progress (verif/foxcode/fox2/source/fox2sim/compute_modules/gt_driver_hal.h:225)
  - Utilities for managing graphics workload state, frame progression, frame pausing/deferral and power-management interaction for GT.
- estimate_sma_fps (verif/foxcode/fox2/source/fox2sim/compute_modules/gt_driver_hal.h:237)
  - Declaration for the estimation helper used by fps_estimator_fiber (SMA = simple moving average estimator used for FPS smoothing and heuristics).
- get_rc0_time_total_sec (verif/foxcode/fox2/source/fox2sim/compute_modules/gt_driver_hal.h:133)
  - Declares a counter-query helper to return the total RC0 (render core active) time in seconds (used by FPS estimation / efficiency checks).
- get_rc0_clocks_total (verif/foxcode/fox2/source/fox2sim/compute_modules/gt_driver_hal.h:146)
  - Declares a counter-query helper to return RC0 clock cycles totals (used by performance accounting).
- ccp_type, supports_iccp_license, get_rand_vf_curve_index (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module.h:34-36)
  - Class/utility declarations that define the ComputeModule interface, license support flags and helper for random VF curve selection used in per-module behavior.

Local Interactions
- The dominant intra-cluster interaction surfaced in the call graph is the GT FPS estimation path:
  - estimate_sma_fps repeatedly calls
    - init (multiple times) (inferred from the repeated edges),
    - GTDriverHAL,
    - HUB_register_agent,
    - HUB_get_config,
    - agent_do_command,
    - agent_reg,
    - agent_writable_reg,
    - do_non_tcm_line,
    - wait_to_driver_load_point_blocking,
    - ia_p0_ratio, ia_p1_ratio, ia_pn_ratio,
    - gt_cap_min_limit, gt_cap_max_limit,
    - get_gt_rpe_ratio,
    - is_inefficient_operation,
    - wait_frame_flip_change,
    - set_post_frame_pause,
    - set_defer_frame_from_display,
    - set_gt_preq,
    - get_ia_pstt_lim, set_ia_pstt_lim,
    - get_balancer_ia, set_balancer_ia.
  - These calls show that the FPS estimator interacts heavily with driver/agent registration/config APIs, balancer/limit helpers, and a set of IA/GT heuristics to decide GT pre-requests and IA limits.
- (approximate call graph)
  - The following Mermaid diagram shows the primary observed call relationships for the FPS estimator. Label: (approximate call graph)

  sequenceDiagram
    participant Est as estimate_sma_fps
    participant Init as init
    participant HAL as GTDriverHAL
    participant HubReg as HUB_register_agent
    participant HubCfg as HUB_get_config
    participant Docmd as agent_do_command
    participant Areg as agent_reg
    participant Awreg as agent_writable_reg
    participant NonTCM as do_non_tcm_line
    participant WaitLoad as wait_to_driver_load_point_blocking
    participant IA_P0 as ia_p0_ratio
    participant IA_P1 as ia_p1_ratio
    participant IA_PN as ia_pn_ratio
    participant GT_MIN as gt_cap_min_limit
    participant GT_MAX as gt_cap_max_limit
    participant GT_RPE as get_gt_rpe_ratio
    participant IE as is_inefficient_operation
    participant WaitFlip as wait_frame_flip_change
    participant PostPause as set_post_frame_pause
    participant DeferDisp as set_defer_frame_from_display
    participant SetPreq as set_gt_preq
    participant IA_PSTT_GET as get_ia_pstt_lim
    participant IA_PSTT_SET as set_ia_pstt_lim
    participant BAL_GET as get_balancer_ia
    participant BAL_SET as set_balancer_ia

    Est->>Init: init (multiple)
    Est->>HAL: GTDriverHAL
    Est->>HubReg: HUB_register_agent
    Est->>HubCfg: HUB_get_config
    Est->>Docmd: agent_do_command
    Est->>Areg: agent_reg
    Est->>Awreg: agent_writable_reg
    Est->>NonTCM: do_non_tcm_line
    Est->>WaitLoad: wait_to_driver_load_point_blocking
    Est->>IA_P0: ia_p0_ratio
    Est->>IA_P1: ia_p1_ratio
    Est->>IA_PN: ia_pn_ratio
    Est->>GT_MIN: gt_cap_min_limit
    Est->>GT_MAX: gt_cap_max_limit
    Est->>GT_RPE: get_gt_rpe_ratio
    Est->>IE: is_inefficient_operation
    Est->>WaitFlip: wait_frame_flip_change
    Est->>PostPause: set_post_frame_pause
    Est->>DeferDisp: set_defer_frame_from_display
    Est->>SetPreq: set_gt_preq
    Est->>IA_PSTT_GET: get_ia_pstt_lim
    Est->>IA_PSTT_SET: set_ia_pstt_lim
    Est->>BAL_GET: get_balancer_ia
    Est->>BAL_SET: set_balancer_ia

- Other internal function relationships (inferred, unverified)
  - The mailbox handling trio (pcode_ucode_mailbox_handling → FOREACH_BIT → pcode_to_ucode_mbx_run_command_intern_blocking) is logically coherent: incoming mailbox handler dispatches to a per-command switch (FOREACH_BIT) and then runs command execution. This chain is marked (inferred, unverified) because the explicit call edges were not provided in the extracted intra-cluster call edges.
  - Fibers that reconcile/percolate requests internally (ccp_hwp_req_fiber, electrical_req_fiber, update_resolved_core_status_fiber) operate in concert to:
    - Gather per-thread HWP votes (ccp_hwp_req_fiber),
    - Monitor core activity and generate electrical P-state votes (electrical_req_fiber),
    - Resolve C-state wishes and inform PCU/PCODE registers (update_resolved_core_status_fiber).
    - The coordination among these fibers and mailbox handlers is essential for correct module-level decisions but detailed call edges were not listed (inferred, unverified).

External Dependencies
- Calls into this cluster (external callers)
  - ComputeModule and its fibers are driven by simulator infrastructure and agent/driver entry points. Known external callers that invoke functionality in this cluster:
    - ComputeModule (construction/initialization)
    - singleton (module-wide singleton initialization)
    - init (global init points)
    - set_sst_pp_level (policy/driver interactions)
    - workload_frame_started (workload event entry)
    - FOREACH_BIT (listed as an external caller into cluster)
    - warm_reset (reset path)
    - ccp_type (type queries)
    - is_cbo_functional (capability queries)
    - do_non_tcm_line (driver helper)
- What this cluster calls externally
  - The cluster relies on a number of low-level helpers and synchronization primitives from other parts of the simulator:
    - weighted_avg (stat smoothing)
    - Thread (fiber/thread primitives)
    - create_reg64_from_hi_and_lo (register helpers)
    - get_bit (bit utilities)
    - set_curr_fiber_identity (fiber identity helpers)
    - reg (register access helpers)
    - wait_changed_blocking (wait helpers)
    - wait_changed_blocking_with_due_time
    - get_any_ia_c0_time_total_sec (IA RC0/counter queries)
    - rnd (random helpers)
- Driver/agent interfaces used by fps estimator and registration code:
  - HUB_register_agent, HUB_get_config, agent_do_command, agent_reg, agent_writable_reg (agent-driver hub interfaces) — these are treated as external subsystems called by the FPS/agent-related code.

Notes / Operational Summary
- The cluster implements the essential bridging layers between per-thread signals (HWP votes, MSR requests or PCODE mailbox commands) and module-level control points (PCU/PCODE updates, GT pre-requests). It contains several fibers that run concurrently to aggregate state and emit hardware-like behavior (wake/wake-lock rules, vote consolidation, FPS estimation).
- The GT FPS estimation path is heavily integrated with agent/driver registration and IA/GT heuristics (inefficiency detection, caps/limits) and is the most externally interacting portion of the cluster according to observed call edges.
- Where call links were not given explicitly, relationships were described as (inferred, unverified) to avoid overstating the static call graph.