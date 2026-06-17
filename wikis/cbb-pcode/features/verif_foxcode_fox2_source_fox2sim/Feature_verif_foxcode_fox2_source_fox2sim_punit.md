Feature: verif_foxcode_fox2_source_fox2sim_punit
=================================================

Feature Name
------------
PUnit simulation memory, logging and instrumentation handler

Feature Description
-------------------
This cluster implements the PUnit (Processing Unit) support used by the fox2 simulation environment. Its responsibilities include:

- Handling DRAM and UC (uncached) memory accesses coming from simulated PUnit code.
- Tracking and managing PUnit transactions (start/complete), transaction breakpoints and execution state.
- Initializing and resolving PUnit symbols, transactions, events, printf-format descriptors and reset handlers from files.
- Aggregating and formatting debug/printf outputs and crash traces from instrumented PUnit runs.
- Logging simulation events, register accesses and statistics to files and optionally emitting raw traces.

The code provides both the public interfaces (memory handler and logger) and internal bookkeeping structures that let the simulator map memory accesses back to variable descriptors and instrumentation points, and produce human-readable debug output for verification.

Key Classes and Functions
-------------------------
- handle_dram_access (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:50)  
  Declares public and private interfaces of the PUnitMemoryHandler class. Core entry for handling memory accesses, retrieving variable descriptors, managing transaction breakpoints and initialization entry points.

- clear_tx_execution (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:70)  
  Private implementation details and helper structures for PUnitMemoryHandler, including transaction tracking info, reset sequence handling and aggregated print-message buffers.

- clear_is_executing (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:76)  
  Defines private members and nested helpers (e.g., PUnitTxBpAsRegister) that simulate breakpoints as registers and maps for caching strings and tracking active transactions.

- var_address_from_uc_access (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:81)  
  Utility that maps an uncached memory access to a PUnit variable/descriptor. Used to translate raw accesses into higher-level variable operations for printing, initialization and instrumentation.

- init_var_list_from_file (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:87)  
  Loads variable descriptors (symbols, addresses, sizes, types) from a descriptor file into internal maps.

- init_tx_list_from_file (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:88)  
  Loads transaction descriptors (transaction ids, names, parameters) from file to support transaction tracking and breakpointing.

- init_event_list_from_file (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:89)  
  Loads event descriptors that the PUnit may raise, enabling mapping of event IDs to names and handling them in the simulator.

- init_printf_list_from_file (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:90)  
  Loads printf/print-message descriptors used to format instrumentation prints emitted by the PUnit.

- init_reset_functions_from_list (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:91)  
  Registers known reset helper functions for PUnit contexts so reset sequences can be simulated/recognized.

- init_symbol_names_from_file (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:92)  
  Loads additional symbol-name mappings to improve disambiguation and human-readable output.

- check_instrumentation_symbol (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:93)  
  Verifies whether an address corresponds to an instrumentation symbol and helps decide special handling.

- get_instance (verif/foxcode/fox2/source/fox2sim/punit/punit_log.h:37)  
  Provides the singleton accessor for the PUnitLogger, which centralizes logging to files and trace outputs.

- init_pcode_mem_enum_data (verif/foxcode/fox2/source/fox2sim/punit/punit_log.h:43)  
  Initializes internal structures used by the logger for formatting memory/register enumerations and pcode-related logging.

- enable_log_to_file (verif/foxcode/fox2/source/fox2sim/punit/punit_log.h:48)  
  Switches the logger to write structured logs to files (control over which file streams are enabled).

- enable_raw_trace (verif/foxcode/fox2/source/fox2sim/punit/punit_log.h:53)  
  Enables raw binary/text traces to be emitted for low-level inspection (useful for post-processing or reproducing runs).

Local Interactions
------------------
The cluster contains a set of utilities and handler callbacks that interact heavily. The provided intra-cluster call edges show two prominent flows: a crash-collection flow (fuzz_crash) and a suspend/interrupt callback flow (suspend_callback).

Approximate call graph (selected, based on provided edges)
(approximate call graph)
- Participants: fuzz_crash, print_message, print_short_message, print_short_message_param, print_raw_tie_access, fuzz_trace, str, suspend_callback, init, read_cr_callback, write_cr_callback, address, isHalted, FOREACH_BIT, cleanup, mute, unmute, set

Mermaid sequence diagram (approximate call graph):
(Note: the diagram below is a schematic mapping of reported edges; it shows actual reported calls. Relationships not in the provided edge list are intentionally omitted or marked as inferred.)

sequenceDiagram
    participant FZ as fuzz_crash
    participant PM as print_message
    participant PT as fuzz_trace
    participant PSP as print_short_message_param
    participant PS as print_short_message
    participant STR as str
    FZ->>PM: call (reported)
    FZ->>PT: call (reported)
    FZ->>PSP: call (reported)
    FZ->>STR: call (reported)
    FZ->>PS: call (reported)
    FZ->>FZ: recursive or repeated (reported)
    participant SC as suspend_callback
    participant INIT as init
    participant RCR as read_cr_callback
    participant WCR as write_cr_callback
    participant ADD as address
    participant HAL as isHalted
    participant FB as FOREACH_BIT
    participant PRRA as print_raw_tie_access
    participant CL as cleanup
    participant MU as mute
    participant UM as unmute
    SC->>INIT: call (reported)
    SC->>RCR: call (reported)
    SC->>WCR: call (reported)
    SC->>ADD: call (reported)
    SC->>HAL: call (reported)
    SC->>FB: call (reported)
    SC->>PM: call (reported)
    SC->>PRRA: call (reported)
    SC->>CL: call (reported)
    SC->>MU: call (reported)
    SC->>UM: call (reported)
    SC->>FB: call (reported)
    SC->>SET: call (reported)

Observations from local interactions
- fuzz_crash is focused on building and emitting crash traces and repeatedly invokes several print/trace helpers (print_message, print_short_message, print_short_message_param, fuzz_trace, str).
- suspend_callback acts as the orchestrator for reacting to a PUnit suspend/halt. It calls initialization routines, read/write callbacks, address resolution and a set of utility macros/helpers (FOREACH_BIT) to inspect registers/state. It also triggers print and raw access output and performs cleanup and mute/unmute around the critical section.
- Many helper functions (print_xxx, print_raw_tie_access, trace helpers) are shared by both flows to produce human-readable logs and traces.

(Interactions marked as "reported" are present in the provided call edges. Any other inferred relationships are not asserted here.)

External Dependencies
---------------------
This cluster both depends on and is called by other parts of the simulator:

Incoming (external callers into this cluster)
- operator (external)
- reset
- return
- init
- cleanup
- FOREACH_BIT (macro / utility)
- punit_reg_accessor_get
- arm_timer
- is_file_handler_open
- get_in_pkgc_reg

These symbols indicate how other parts of the simulator drive the PUnit handlers (reset/init sequence, register access, timers, and file/log control).

Outgoing (this cluster calls externally)
- ComputeModule
- TO_64
- simtime_t_to_string
- get_bit
- value
- reg_size
- reg
- wait_changed_blocking
- open
- what

These show the cluster relies on simulation utilities (time formatting, bit/value helpers), register abstractions, synchronization primitives and standard file I/O / error reporting.

Cross-cutting flows
-------------------
- access_dram_handler: The cluster is visited by at least one cross-cutting flow that routes DRAM/UC accesses through the punit memory handler. That flow is responsible for resolving DRAM accesses back to PUnit variables or instrumentation points and then invoking the logging/trace functionality described above.

Notes for maintainers
---------------------
- The header-centric layout suggests many inline or header-only helper implementations; keep initialization and parsing functions (init_*_from_file) well-documented and tolerant to missing/partial descriptor files.
- The interaction surface for printing and crash trace generation is central for debug workflows — changes to print/trace helpers will affect many flows and should preserve stable formatting or provide versioning.
- Breakpoint-as-register simulation (PUnitTxBpAsRegister and related data) is a critical piece for reproducing transaction-level behavior; ensure register accessor semantics are consistent with punit_reg_accessor_get callers.