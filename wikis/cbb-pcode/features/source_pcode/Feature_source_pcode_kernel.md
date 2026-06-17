Feature Name
- Pcode Kernel — FastPath Event Mapping and TSC/XTAL Time Utilities (source_pcode_kernel)

Feature Description
- This cluster implements two related capabilities used by the pcode kernel:
  - FastPath event description and mapping: compact, macro-driven definitions of "fastpath" hardware/software events, including support for single- and two-level fastpath masks and instantiation of concrete fastpath→event mappings used by the runtime to dispatch events quickly.
  - Hardware clock / timestamp utilities: management and sampling of on-board oscillator (XTAL) and Time-Stamp-Counter (TSC) clocks, conversions between TSC, XTAL, and other time units, and support for initializing, downloading, or invalidating TSC-related hardware state used by timers and scheduling logic.

- Together these features solve two common embedded/kernel problems:
  - Efficient event dispatch for hot (fast) I/O paths using compact masks and generated mappings to minimize runtime overhead.
  - Accurate, low-level timekeeping and conversion utilities that let kernel components sample and convert between different hardware clocks (XTAL/TSC/BCLK), install/arm timers, and coordinate timeouts and hardware-downloading operations.

Key Classes and Functions
- FastPath / event mapping (fastpath_event_desc.h)
  - io_fastpath_global_bit (source/pcode/kernel/fastpath_event_desc.h:20)
    - Implements parts of the FastPathEventDesc constructor for configurations that use two-level fastpaths. Contains helper logic and macros to create fastpath-event connections and instantiate specific fastpath configurations.
  - io_header_2nd_level (source/pcode/kernel/fastpath_event_desc.h:21)
    - Implements constructor logic to generate second-level fastpath masks. Defines macros for single- and two-level fastpath mappings and generates the secondary mask tables used by the fastpath dispatcher.
  - fastpaths_to_events_map (source/pcode/kernel/fastpath_event_desc.h:22)
    - Core generator for second-level fastpath mask creation inside FastPathEventDesc. Provides macros and data setup for mapping hardware fastpath indices to event descriptors and initializes several common fastpath configurations.

- TSC / XTAL time utilities (tsc.h)
  - get_xtal_freq_in_tenth_mhz (source/pcode/kernel/tsc.h:38)
    - Returns/reads the XTAL frequency expressed in 0.1 MHz units. Part of the high-level interface for converting and managing clock frequencies within the kernel.
  - resolve_xtal_freq (source/pcode/kernel/tsc.h:49)
    - Resolves/validates the configured XTAL frequency, used during initialization and when deriving scaling factors between clocks.
  - init_tsc100 (source/pcode/kernel/tsc.h:58)
    - Initiates the TSC download/initialization sequence (the "100" suffix indicates the particular download or calibration procedure).
  - trigger_tsc_download (source/pcode/kernel/tsc.h:64)
    - Starts a TSC download / calibration operation to synchronize TSC and XTAL references.
  - wait_tsc_download_to_finish (source/pcode/kernel/tsc.h:65)
    - Blocking wait that completes when a previously triggered TSC download finishes.
  - do_dfd_tsc_invalidation_and_download_blocking (source/pcode/kernel/tsc.h:67)
    - Utility that invalidates DFD/TSC state and performs a blocking download; used when coherent TSC state must be re-established.
  - xtal_to_tsc (source/pcode/kernel/tsc.h:79)
    - Converts an XTAL-derived tick count / duration to the equivalent TSC ticks.
  - tsc_to_xtal (source/pcode/kernel/tsc.h:81)
    - Converts TSC ticks back to XTAL ticks/duration.
  - sample_tsc (source/pcode/kernel/tsc.h:92)
    - Samples the full-width TSC value (used by timers and scheduling).
  - sample_tsc_low (source/pcode/kernel/tsc.h:93)
    - Samples the low 32 bits (or low portion) of TSC, useful for fast, non-atomic reads where full-width atomicity is not necessary.
  - sample_xtal (source/pcode/kernel/tsc.h:99)
    - Samples the XTAL/referenced clock source; used to cross-calibrate with TSC or derive frequency measurements.
  - sample_xtal_low (source/pcode/kernel/tsc.h:104)
    - Low/fast sampling variant of sample_xtal.

Local Interactions
- The cluster contains two main interaction domains:
  1. Timer / TSC sampling and timer update code paths
     - update_hw_timer → find_next_due_time_and_arm_hw_timer
     - update_hw_timer → sample_tsc
     - These edges indicate the timer updater asks for the next deadline and samples the TSC to arm the hardware timer appropriately (both edges shown in the provided intra-cluster graph).
  2. Error/assert and reset handling
     - _issue_rassert_mca → fill_error_descriptor
     - _issue_rassert_mca → write_to_machine_check_registers
     - _issue_rassert_mca → trigger_mca
     - _issue_rassert_mca → uc_hang
     - _issue_rassert_mca → reset_fsm_addr_array
     - _issue_rassert_mca → collect_reset_fsm_status
     - _issue_rassert_mca → FOREACH_BIT
     - _issue_rassert_mca → issue_mca
     - _issue_rassert_mca → sample_sb_access_registers
     - _issue_rassert_mca → _issue_rassert_mca (recursive call)
     - _issue_rassert_mca → sec_duration_to_tsc
     - _issue_rassert_mca → action
     - The above edges show a central assertion/MCA issuing routine that coordinates preparing error descriptors, writing machine-check registers, triggering the MCA, and performing low-level sampling and reset-FSM collection. The routine even recurses (or re-invokes itself) in some paths.
  3. Event dispatch / fastpath execution grouping
     - append_execution_group → issue_io_fastpath_global_events
     - append_execution_group → get_event_payload
     - append_execution_group → consume_next_event
     - append_execution_group → register_transactions
     - append_execution_group → post_reset_init
     - These edges show the flow inside code that assembles or appends an execution group: it consumes events, extracts payloads, issues global fastpath I/O events, registers transactions, and performs post-reset initialization steps.

- (approximate call graph)
  - Mermaid sequence diagram (approximate call graph)
    Note: Only relationships present in the provided intra-cluster edges are asserted below; other connections are marked "(inferred, unverified)" if mentioned.
    sequenceDiagram
      participant update_hw_timer
      participant find_next_due_time_and_arm_hw_timer
      participant sample_tsc
      update_hw_timer->>find_next_due_time_and_arm_hw_timer: call
      update_hw_timer->>sample_tsc: call
      participant _issue_rassert_mca
      participant fill_error_descriptor
      participant write_to_machine_check_registers
      participant trigger_mca
      participant uc_hang
      participant reset_fsm_addr_array
      participant collect_reset_fsm_status
      participant FOREACH_BIT
      participant issue_mca
      participant sample_sb_access_registers
      participant sec_duration_to_tsc
      participant action
      _issue_rassert_mca->>fill_error_descriptor: call
      _issue_rassert_mca->>write_to_machine_check_registers: call
      _issue_rassert_mca->>trigger_mca: call
      _issue_rassert_mca->>uc_hang: call
      _issue_rassert_mca->>reset_fsm_addr_array: call
      _issue_rassert_mca->>collect_reset_fsm_status: call
      _issue_rassert_mca->>FOREACH_BIT: call
      _issue_rassert_mca->>issue_mca: call
      _issue_rassert_mca->>sample_sb_access_registers: call
      _issue_rassert_mca->>_issue_rassert_mca: call (recursive)
      _issue_rassert_mca->>sec_duration_to_tsc: call
      _issue_rassert_mca->>action: call
      participant append_execution_group
      participant issue_io_fastpath_global_events
      participant get_event_payload
      participant consume_next_event
      participant register_transactions
      participant post_reset_init
      append_execution_group->>issue_io_fastpath_global_events: call
      append_execution_group->>get_event_payload: call
      append_execution_group->>consume_next_event: call
      append_execution_group->>register_transactions: call
      append_execution_group->>post_reset_init: call

- Notes on inferred relationships (unverified)
  - The fastpath generation helpers (io_fastpath_global_bit, io_header_2nd_level, fastpaths_to_events_map) are used by append_execution_group and the fastpath event issuer to establish mappings and masks at compile/runtime-init (inferred, unverified from provided edges).
  - Many of the TSC functions are tightly coupled (xtal_to_tsc, tsc_to_xtal, get_xtal_freq_in_tenth_mhz, sample_tsc, sample_xtal) and are typically called together by timer and calibration code (inferred, unverified beyond edges that reference sample_tsc).

External Dependencies
- Callers into this cluster (external entry points observed)
  - signal_event — external event signalling may route into fastpath/event dispatch logic.
  - operator — (context-specific operator entry) may call into cluster utilities.
  - sbclk_to_xtal — external time conversion helpers call into XTAL/TSC code paths.
  - sample_tsc_low — an external consumer may call the low TSC sample helper in this cluster.
  - get_xtal_freq_in_tenth_mhz — provided as an externally callable helper to query frequency.
  - _flow, init — lifecycle/initialization callers that set up fastpaths or TSC init routines.
  - sample_tsc, wait_tsc_download_to_finish, xtal_to_tsc — higher-level components call these functions to perform sampling and conversions.

- External modules / functions this cluster calls
  - now — high-level time source; used by timers and conversions.
  - pre_fw_update_halt — called before firmware updates (for halting or syncing clocks).
  - xtal_to_tsc — (both an internal helper and external function; cluster calls conversion helpers as needed).
  - setup_interrupt_handlers — used during initialization to wire timer/interrupt handlers.
  - read_io_32b_direct — low-level IO access used by fastpath/TSC sampling.
  - __attribute__ — build/ABI annotations used in headers (meta dependency).
  - sec_duration_to_tsc — helper used by MCA/assert code to convert durations to TSC ticks.
  - value — generic helper used by event payload / descriptor code.
  - FOREACH_BIT_CSM_64 — bit-iteration utility used by MCA/reset and fastpath mask generation.
  - str — string utilities used for diagnostics/logging.

- Practical notes
  - The fastpath macros and the FastPathEventDesc constructor are heavily macro-driven and produce compact tables/masks that other, higher-level event-dispatch code expects. Changing the macros requires care to preserve mapping invariants.
  - The TSC/XTAL code is sensitive to hardware initialization order: functions such as init_tsc100, trigger_tsc_download, and wait_tsc_download_to_finish coordinate with firmware/boot stages and may call out to platform-specific firmware hooks (pre_fw_update_halt) or low-level IO.

Relevant files
- source/pcode/kernel/fastpath_event_desc.h
- source/pcode/kernel/tsc.h

If you need, I can:
- Expand the per-function summaries with more code-level details (arguments/returns) if you provide the function prototypes.
- Produce a dependency graph in DOT format or generate a more detailed sequence diagram restricted to a particular code path (e.g., TSC init).