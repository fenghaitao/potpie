Feature Name
- DFX (Design-for-Debug) Flows — runtime sideband/watcher/injector framework (module::source/pcode/flows/dfx_flows)

Feature Description
- This cluster implements the on-target/host-driven DFX (Design-for-Debug) flows: sideband register reads/writes, watcher/evaluator logic, statistical tracking, injection of faults or data (SB/PMSB/memory), and RTB (Runtime Trace Buffer) programming and trigger handling. It provides:
  - configurable watchers that sample sideband or memory values, apply masks and type-specific handling, compute deltas and rates-of-change, and evaluate match conditions (EQ/GT/LT/NE/RANGE);
  - statistics and histogram updates (min/max/hits);
  - mechanisms to inject signals or write MMIO/sideband registers as part of a debug action;
  - a fast / slow transaction execution path for periodic sampling and injection (fast tx handler and slow tx wrapper);
  - RTB programming and event recording support;
  - explicit trigger actions that can cascade (pulse pins, stop traces, issue MCAs, stall, etc.).
- Problem solved: provides a unified, programmable runtime debug pipeline that can observe hardware state, decide when a condition of interest occurs (including edge detection and cutoffs), update diagnostics, and optionally actuate hardware (writes/injects/trace/stop) for DFX tasks in production or lab environments.

Key Classes and Functions
- evaluate_per_value_type (source/pcode/flows/dfx_flows/dfx_utils.cpp:134)
  - Orchestrates full evaluation for a single value type: applies masks, computes delta and dv/dt, updates statistics, and invokes the final raw evaluation/comparison.
- run_trigger_action (source/pcode/flows/dfx_flows/dfx_flows.cpp:158)
  - Executes the configured debug action(s). Applies signal block overrides, pulses NOA signals, triggers trace stops, issues MCAs, stalls processors, invokes RTB or timer-based flows, and may recursively invoke other actions as configured.
- write (source/pcode/flows/dfx_flows/dfx_sb_injector.cpp:99)
  - Writes to Sideband (SB) or Private Memory Sideband (PMSB) registers. Supports 32-/64-bit accesses and applies a data mask to preserve unmasked bits for partial updates.
- dfx_flows_fast_tx (source/pcode/flows/dfx_flows/dfx_flows.cpp:30)
  - Fast-path handler for periodic DFX transactions: programs RTB where needed, executes watchers, performs SB/PMSB writes and memory injections, and manages timers for periodic execution.
- run_tx (source/pcode/flows/dfx_flows/dfx_sb_injector.cpp:54)
  - Primary transaction logic for the GPSB/Xtor injector: handles opcode-driven state machine (random generation, copy, save/restore, toggle), and manages internal injector state across calls.
- read (source/pcode/flows/dfx_flows/dfx_watcher.cpp:26)
  - Hardware register reader used by watchers and trigger code. Chooses 32-/64-bit read variants.
- apply_mask_with_type_consideration (source/pcode/flows/dfx_flows/dfx_utils.cpp:25)
  - Applies a bitmask to raw values with special handling for signed/unsigned/floating-point types (including sign-extension).
- program_rtb (source/pcode/flows/dfx_flows/dfx_flows.cpp:119)
  - Initializes/configures the Runtime Trace Buffer: clears registers, configures signal I/O and event triggers, and enables RTB/event recorder hardware.
- run_evaluate (source/pcode/flows/dfx_flows/dfx_watcher.cpp:106)
  - Evaluates enabled SB and VAR watchers according to configured AND/OR logic; triggers configured action when the composed condition is satisfied.
- evaluate_raw (source/pcode/flows/dfx_flows/dfx_utils.cpp:76)
  - Compares a raw value against match conditions using opcodes (EQ, GT, LT, NE, RANGE). Can perform optional MMIO writes or NOA printing before or after comparison.
- update_statistics (source/pcode/flows/dfx_flows/dfx_utils.cpp:107)
  - Updates statistical metrics: tracks minimum and maximum values and increments histogram buckets for values that fall into configured ranges.
- dfx_flows_tx (source/pcode/flows/dfx_flows/dfx_flows.cpp:77)
  - Slow-path transaction manager: configures timers/delays and invokes the fast tx handler to perform periodic DFX processing.
- do_action (source/pcode/flows/dfx_flows/dfx_watcher.cpp:138)
  - Determines whether to carry out the trigger action based on cutoff durations, edge-mode settings, and the current evaluation state.
- reg (source/pcode/flows/dfx_flows/dfx_watcher.cpp:48)
  - Reads a PMSB register (32-/64-bit) with a 4 ms timeout; used by watchers for direct sideband sampling.
- read (declaration) (source/pcode/flows/dfx_flows/dfx_watcher.h:57)
  - Declares watcher-facing read/evaluate APIs used by other modules in the cluster.

Local Interactions
- Overview
  - The cluster is organized around two primary execution flows: evaluation (sampling → mask/type handling → stats → comparison → action) and injection (writes/mmio/sideband programming/RTB). Central coordination is handled by run_trigger_action and the fast/slow tx functions.
- Call relationships (derived from intra-cluster call graph)
  - write (dfx_sb_injector.cpp:99)
    - → run_trigger_action (invokes configured post-write debug actions)
    - → read (reads back values as part of write verification or state handling)
    - → write (may call other write helpers / recursive write paths)
    - → reg (reads PMSB with timeout)
    - → calculate_min_max (inferred caller to update statistical ranges; listed as a local interaction)
  - run_trigger_action (dfx_flows.cpp:158)
    - → read (samples sideband/MMIO data to evaluate conditions)
    - → write (performs sideband/MMIO writes as part of the action)
    - → write_mmio (performs direct MMIO writes — external helper)
    - → apply_mask_with_type_consideration (applies mask & performs sign/float handling)
    - → calculate_delta_and_dvdt_with_type (computes deltas and dv/dt — inferred helper)
    - → evaluate_raw (performs final match comparison)
    - → update_statistics (updates min/max/histogram)
    - → evaluate_per_value_type (runs the full per-type pipeline)
    - → dfx_flows_fast_tx (invokes fast-path transaction handler for periodic actions)
    - → dfx_flows_tx (invokes slow-path timer-managed transaction)
    - → program_rtb (configures RTB if requested by action)
    - → run_trigger_action (can recursively call itself to compose actions)
    - → read (additional sideband reads as needed)
    - → write_mmio (additional MMIO writes)
- (approximate call graph)
  - Note: only relationships present in the provided intra-cluster edges are asserted below. Any missing helper invocations are labeled inferred/unverified.

  sequenceDiagram (approximate call graph)
    participant Trigger as run_trigger_action
    participant SBWrite as write
    participant Read as read
    participant ApplyMask as apply_mask_with_type_consideration
    participant EvalRaw as evaluate_raw
    participant EvalPer as evaluate_per_value_type
    participant Stats as update_statistics
    participant FastTX as dfx_flows_fast_tx
    participant SlowTX as dfx_flows_tx
    participant ProgramRTB as program_rtb

    SBWrite->>Trigger: run trigger action (write -> run_trigger_action)
    Trigger->>Read: sideband/MMIO read (run_trigger_action -> read)
    Trigger->>SBWrite: perform SB write (run_trigger_action -> write)
    Trigger->>ApplyMask: apply mask (run_trigger_action -> apply_mask_with_type_consideration)
    Trigger->>EvalRaw: compare/evaluate (run_trigger_action -> evaluate_raw)
    Trigger->>Stats: update stats (run_trigger_action -> update_statistics)
    Trigger->>EvalPer: evaluate per-type pipeline (run_trigger_action -> evaluate_per_value_type)
    Trigger->>FastTX: schedule fast tx (run_trigger_action -> dfx_flows_fast_tx)
    Trigger->>SlowTX: schedule slow tx (run_trigger_action -> dfx_flows_tx)
    Trigger->>ProgramRTB: program RTB (run_trigger_action -> program_rtb)
    Trigger->>Trigger: possible recursive/cascaded actions (run_trigger_action -> run_trigger_action)

External Dependencies
- External callers into this cluster (functions/modules that call into this DFX cluster)
  - read_dword — may call the watcher/reader APIs for 32-bit reads
  - evaluate_raw — external call path to raw comparison helper
  - run_trigger_action — entry point invoked externally to execute debug actions
  - get_result — used by external code to retrieve watcher/evaluation results
  - init — initialization entry points that set up RTB/watchers/injectors
  - write — external users invoke sideband/memory writes via this cluster
  - evaluate_condition / evaluate — high-level evaluation APIs that use run_evaluate/do_action
  - write_mmio — used by this cluster and provided by an external MMIO helper
  - calculate_min_max — external helper used to derive ranges (listed as caller/callee in interactions)
- External services / helpers this cluster calls
  - get_result (retrieve results from lower-level buffers)
  - get_data64 (generic 64-bit data fetch helper)
  - write (general write helpers / lower-level transport)
  - sample_tsc (timestamping for dv/dt computation)
  - get_big_ccp_mask (mask helper for large bitfields)
  - init (platform/hardware init helpers used by program_rtb and tx initialization)
  - write_portid_override (port/sideband override writing)
  - calculate_min_max (range calculation helper)
  - REGISTER_FAST_EVENT_HANDLER (timer/event registration for periodic tx)
  - FOREACH_BIT (bit-iteration utility used for histogram or mask handling)
- Hardware/Platform dependencies
  - Sideband/PMSB read/write primitives (platform-specific transport)
  - MMIO write path (write_mmio)
  - RTB and Event Recorder hardware (program_rtb)
  - Timing source (sample_tsc) for dv/dt and cutoff logic

Notes and Implementation Observations
- The design separates type-aware masking & delta computation (dfx_utils) from action orchestration and transaction scheduling (dfx_flows). Watchers encapsulate sampling and evaluation, then rely on shared utils for comparison and statistics.
- run_trigger_action is the high-level orchestrator and therefore is the primary place where cascaded operations (reads, writes, RTB programming, firing timers, and invoking tx handlers) occur. It must be resilient to recursive invocation and to long-running operations such as MMIO or RTB programming.
- evaluate_per_value_type is the per-value worker that makes it straightforward to extend evaluation rules to new types (signed/unsigned/float) with correct masking, delta, and histogram handling.
- The fast/slow tx split enables low-latency periodic execution while keeping timer management and scheduling outside the tight fast path.

If you want, I can:
- produce a more detailed sequence diagram for a particular workflow (watcher sample → evaluate → action → RTB program);
- extract a function-call matrix or annotate which parameters/structures are passed between the key functions.