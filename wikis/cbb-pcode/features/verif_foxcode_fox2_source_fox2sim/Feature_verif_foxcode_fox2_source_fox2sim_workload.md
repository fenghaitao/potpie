Feature Name
- Workload scheduling and scaling for fox2sim (verif_foxcode_fox2_source_fox2sim_workload)

Feature Description
- This feature implements the workload parsing, scheduling, execution and frequency-aware scaling logic used by fox2sim. It reads CSV workload descriptions, maps logical workload phases (WPCs) to target engines (IA cores, GT, CLR), enqueues and schedules parts across engines (including serial splitting and affinity-aware assignment), blocks and waits for instruction counts or synchronization barriers (VSYNC/non-VSYNC), and applies runtime scaling of IPC/AR values based on relative engine/CLR/DDR frequencies.
- It solves two related problems:
  1. Converting symbolic workload traces / WPCs into timed work executed on simulated engines while preserving timing constraints (frame targets, max times, VSYNC semantics).
  2. Adapting phase characteristics to runtime platform conditions (frequency/power states) so the simulation models IPC, memory stall contribution and effective instruction progress under dynamic scaling.

Key Classes and Functions
(Each entry cites name and file:start_line as available.)

- workload_scaling_func (verif/foxcode/fox2/source/fox2sim/workload/workload_scaling.cpp:64)
  - Core workload scaling routine. Calculates relative frequency scaling factors between engines, CLR and DDR, and adjusts IPC and AR (access rate / memory behavior) for all active engines and CLR according to measured/assumed frequency ratios.

- ospm_agent_command_prefix (verif/foxcode/fox2/source/fox2sim/workload/workload_wpc.h:42)
  - Helpers to build OSPM agent command prefixes; contains routines used when constructing commands or metadata for workload phases (e.g., gathering priority, base metrics conversions).

- is_high_priority_workload (verif/foxcode/fox2/source/fox2sim/workload/workload_wpc.h:60)
  - Determines whether a workload should be treated as high-priority. Implements detection logic based on workload type, derives instruction counts from base cycles and IPC, computes memory-stall ratios and returns char/string descriptors used in logs.

- inst (verif/foxcode/fox2/source/fox2sim/workload/workload_wpc.h:81)
  - Converts base cycles and IPC into an instruction count, computes memory stall ratios and LLC stall contributions, manages sampling frequency vectors, and provides formatted output for workload phase characteristics.

- mem_stall_ratio (verif/foxcode/fox2/source/fox2sim/workload/workload_wpc.h:107)
  - Computes memory stall ratios by comparing MLC/LLC stall cycles to base cycles and reports LLC contribution relative to total stalls. Used by inst and scaling logic.

- llc_stall_part (verif/foxcode/fox2/source/fox2sim/workload/workload_wpc.h:116)
  - Computes the fraction of memory stalls attributable to LLC (last-level cache) and stores sampled frequency metrics; used when splitting/sampling WPCs or reporting per-phase metrics.

- wpc (verif/foxcode/fox2/source/fox2sim/workload/workload_parser.cpp:115)
  - Core WPC handling in parser: decides target engine mask for a phase (IA cores vs a specific core), creates WorkloadPhase(s), and enqueues/schedules them on the WorkloadProcessor.

- do_one_iteration (verif/foxcode/fox2/source/fox2sim/workload/workload_parser.cpp:69)
  - Drives a single pass of workload execution for a CSV file: parses the file, iterates blocks of workload, enforces timing and synchronization constraints (VSYNC/non-VSYNC), and pushes work into the scheduling layer.

- reader (verif/foxcode/fox2/source/fox2sim/workload/workload_parser.cpp:71)
  - CSV reader and parser wrapper used by the parser flow. Responsible for reading sequential blocks, extracting workload metadata and phases, managing timing barriers, and invoking wpc/create-schedule operations.

- end_block_barrier_blocking_VSYNC (verif/foxcode/fox2/source/fox2sim/workload/workload_parser.cpp:243)
  - VSYNC mode end-of-block handler. Synchronizes GT and IA work against a VSYNC barrier, detects late/early completion relative to the frame target, marks frame drops and applies the required waits or time adjustments.

- end_block_barrier_blocking_NON_VSYNC (verif/foxcode/fox2/source/fox2sim/workload/workload_parser.cpp:309)
  - NON-VSYNC end-of-block handler. Waits for all work to complete within target and max time windows. Logs missed targets and attempts recovery actions when deadlines are exceeded.

- wait_instructions_blocking (verif/foxcode/fox2/source/fox2sim/workload/workload_processor.cpp:33)
  - Low-level blocking wait used by processors to pause until a core has executed a given number of instructions. Observes MIPS register changes, handles timeout conditions and reacts to external abort/KILL signals.

- select_available_engine (verif/foxcode/fox2/source/fox2sim/workload/workload_processor.cpp:375)
  - Engine selection routine used by schedulers. Uses busy masks, per-engine affinity preference, and power state hints to choose the best available core; if several are available it may choose randomly among candidates.

- serial_scheduler_fiber (verif/foxcode/fox2/source/fox2sim/workload/workload_processor.cpp:418)
  - Fiber that performs serial scheduling: splits a WPC into N equal parts and executes them sequentially on engines with affinity bias (preferring the same engine when possible). It handles blocking for completion of each sub-part.

- split_wpc (verif/foxcode/fox2/source/fox2sim/workload/workload_processor.cpp:421)
  - Splits a WPC into equal parts and iteratively schedules them across available engines, managing synchronization registers and decrementing completion markers as parts finish.

Local Interactions
- The cluster uses a small number of central control points: a CSV parser/reader (reader, do_one_iteration), WPC construction (wpc, inst, mem_stall_ratio, llc_stall_part), a scheduling/execution layer (WorkloadProcessor and functions in workload_processor.cpp such as select_available_engine, split_wpc, serial_scheduler_fiber, wait_instructions_blocking) and scaling logic (workload_scaling_func).
- A bit-iteration macro (FOREACH_BIT) is heavily used to perform per-engine operations; in the provided intra-cluster call graph this macro dispatches to many of the functions in this cluster.

(approximate call graph)
- The graph below only asserts call-edges provided in the intra-cluster call list. Edges not present in that list are omitted or explicitly marked "(inferred, unverified)".

```mermaid
flowchart LR
  FOREACH_BIT --> wpc
  FOREACH_BIT --> WorkloadProcessor
  FOREACH_BIT --> wait_instructions_blocking
  FOREACH_BIT --> find_re
  FOREACH_BIT --> do_non_tcm_line
  FOREACH_BIT --> debug_running_engines_list
  FOREACH_BIT --> choose_random_bit_from_mask
  FOREACH_BIT --> select_available_engine
  FOREACH_BIT --> serial_scheduler_fiber
  FOREACH_BIT --> split_wpc
  FOREACH_BIT --> serial_schedule
  FOREACH_BIT --> enqueue_engine_work
  FOREACH_BIT --> get_busy_engines_logical_mask
  FOREACH_BIT --> add_to_wpcs_list
  FOREACH_BIT --> engine_work_consume_fiber
  FOREACH_BIT --> swap_wpcs_head
  FOREACH_BIT --> shorten_wpcs_head
  FOREACH_BIT --> processor
  FOREACH_BIT --> workload_scaling_fiber
  FOREACH_BIT --> workload_type_demux
  FOREACH_BIT --> workload_type_to_string
  FOREACH_BIT --> ospm_agent_command_prefix
  FOREACH_BIT --> is_high_priority_workload
  FOREACH_BIT --> inst
```

Notes on interaction patterns (textual)
- The parser layer (reader / do_one_iteration) creates WPCs via wpc and inst; these WPC objects carry IPC, memory stall and instruction count data (computed with inst(), mem_stall_ratio(), llc_stall_part()).
- Scheduling is decentralized across per-engine handlers: split_wpc and serial_scheduler_fiber orchestrate breaking a phase into parts, select_available_engine chooses suitable engines, and wait_instructions_blocking waits for completion.
- workload_scaling_func adjusts the per-phase IPC/AR based on runtime frequencies; this function is integrated into scheduling/execution so phases reflect scaled performance.
- Many engine-level actions are performed inside loops using a FOREACH_BIT macro — this macro is responsible for dispatching a lot of per-core behavior (the call graph above reflects those dispatch edges).

(approximation / inferred relationships)
- The diagram intentionally omits inferred direct calls such as "reader -> wpc" or "wpc -> WorkloadProcessor" unless explicitly present in the provided call edges. In the actual implementation these relationships do exist (reader/parser assemble WPCs and hand them off to the processor), but those edges were not included in the supplied call-edge list and are therefore labeled as inferred/unverified in this document.

External Dependencies
- External callers into this cluster:
  - parse_workload_type (external)
  - workload_type_demux (external — also referenced within the cluster via FOREACH_BIT)
  - wait_instructions_blocking (appears both as an exposed function and used internally)
  - FOREACH_BIT macro usage sites outside cluster
  - do_non_tcm_line
  - reader (as an entry point called from outside test harnesses or higher-level parser)
  - inst (exposed/used externally)
  - WorkloadProcessor (entrypoint used by the rest of the simulation harness)
  - WorkloadParser

- What this cluster calls / depends on externally:
  - weighted_avg (helper math)
  - wait_value_match_blocking_with_due_time (synchronization primitive / timed waits)
  - MyBaseException (exception type used for error propagation)
  - singleton (global accessors / configuration)
  - PowerModule (power/frequency state queries)
  - POPCNT (popcount helper, likely bitmask operations)
  - wait_for_signal (synchronization primitive)
  - issue_non_tcm_do_parser_line (out-of-cluster parser-side helper)
  - timedout (timeout helper)
  - VERIFY_THAT (test/assert macros used by verification/validation code)

Summary / Takeaway
- This cluster implements the end-to-end flow for converting workload descriptions into timed, frequency-aware simulated execution: parsing, characterization (IPC, stalls, inst count), scheduling (affinity, splitting, selection), execution blocking/waits, and scaling. It is centered on WPC handling and WorkloadProcessor scheduling actors and relies on a FOREACH_BIT-style dispatch to apply per-core scheduling logic. The scaling function ensures workload characteristics reflect the dynamic platform state (frequencies/power), which is crucial for realistic performance simulation.