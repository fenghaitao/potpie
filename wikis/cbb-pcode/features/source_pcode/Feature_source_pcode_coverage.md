Feature: source_pcode_coverage
=============================

Feature Name
------------
source_pcode_coverage — Runtime coverage collection and crash-data dumping for p-code execution.

Feature Description
-------------------
This cluster implements runtime coverage collection, integrity checking, and controlled dumping of coverage / crash data to disk. It provides:

- A lightweight probe called from instrumented p-code at runtime to record coverage events.
- Initialization and one-time setup for coverage runtime state (locks, file descriptors, buffers).
- Integrity validation and resetting of the in-memory coverage data structures (linked lists, counters).
- A state-machine-based "dump in chunks" writer that serializes coverage/crash records into a file (handles header, chunk boundaries, partial writes).
- Concurrency primitives and collection-state flags to coordinate safe dump/reset between threads or signal/terminate paths.
- Error reporting limited to the first observed error to avoid spamming stderr.

This solves the problem of capturing execution coverage and crash-relevant data from an instrumented runtime, validating the internal data before dumping, and reliably writing possibly large datasets to disk in small, robust chunks while minimizing contention.

Key Classes and Functions
-------------------------
(Each entry cites the function name and its start location)

- init (source/pcode/coverage/libcov-core-small-custom.h:39)  
  One-time initialization of global/static runtime state: locks, file descriptors, buffers, state flags.

- error_report (source/pcode/coverage/libcov-core-small-custom.h:72)  
  Report a single formatted error to stderr (ensures only the first error is emitted).

- cov_check (source/pcode/coverage/libcov-core-small-custom.h:112)  
  Validate the coverage/crash data structures (checks for memory corruption and cycles in the linked list). Returns a negative object count on success or an error code when corruption is detected.

- cov_reset (source/pcode/coverage/libcov-core-small-custom.h:170)  
  Reset all coverage data to zero/empty after successful integrity verification. Clears lists and counters.

- tryLockSpin (source/pcode/coverage/libcov-core-small-custom.h:207)  
  Spin-loop attempt to acquire an internal lock to reduce contention during short critical regions.

- cov_probe_v12 (source/pcode/coverage/libcov-core-small-custom.h:227)  
  Main runtime probe invoked by instrumented code to mark a probe as executed. Ensures the coverage object is initialized and updates per-probe metadata/counters.

- formatNumber (source/pcode/coverage/libcov-core-small-custom.h:279)  
  Format an unsigned long into a decimal string in an internal shared buffer (used when writing numeric counters to output).

- dumpPart (source/pcode/coverage/libcov-core-small-custom.h:321)  
  A state-machine that writes crash/coverage data to a file in chunks. Manages file open, header write, and incremental serialization across multiple invocations.

- cov_dumpPart (source/pcode/coverage/libcov-core-small-custom.h:417)  
  Higher-level routine that attempts to dump a portion of the crash data to the output file (calls into dumpPart/dump logic).

- Coverage API declarations (source/pcode/coverage/coverage.h)  
  - dump_if_requested (source/pcode/coverage/coverage.h:11) — entry used to conditionally trigger a dump.  
  - dump (source/pcode/coverage/coverage.h:17) — request a full dump.  
  - close (source/pcode/coverage/coverage.h:22) — close any open coverage files / cleanup.  
  - write (source/pcode/coverage/coverage.h:27) — write coverage data out to disk.  
  - flush_buff (source/pcode/coverage/coverage.h:32) — flush internal write buffers.  
  - set_cov_collection_in_progress (source/pcode/coverage/coverage.h:35) — manage collection-state flags (marking collection in progress / clearing it).

- (internal) cov_term — termination/dump orchestrator (inferred from call graph)  
  Orchestrates shutdown-time validation, dump, and resource cleanup. Calls validation, formatting, write helpers and toggles collection-state flags.

Local Interactions
------------------
This cluster contains several tightly-coupled helpers. The call edges below summarize internal relationships (approximate). Only relationships present in the supplied call-edge list are asserted here; other relationships are inferred but not asserted.

(approximate call graph)
- write → getpid (system)
- write → open (system)
- write → write (system)
- write → close (system)
- cov_term → getpid (system)
- cov_term → open (system)
- cov_term → close (system)
- cov_term → write (system)
- cov_term → set_cov_collection_in_progress (source/pcode/coverage/coverage.h:35)
- cov_term → clear_cov_collection_in_progress (inferred)
- cov_term → init (source/pcode/coverage/libcov-core-small-custom.h:39)
- cov_term → stringCopy (inferred, unverified)
- cov_term → error_report (source/pcode/coverage/libcov-core-small-custom.h:72)
- cov_term → isInitialized (inferred, unverified)
- cov_term → cov_check (source/pcode/coverage/libcov-core-small-custom.h:112)
- cov_term → cov_eventCount (inferred, unverified)
- cov_term → cov_reset (source/pcode/coverage/libcov-core-small-custom.h:170)
- cov_term → error_report_limit (inferred, unverified)
- cov_term → tryLockSpin (source/pcode/coverage/libcov-core-small-custom.h:207)
- cov_term → cov_probe_v12 (source/pcode/coverage/libcov-core-small-custom.h:227)
- cov_term → write_errorCheck (inferred, unverified)
- cov_term → formatNumber (source/pcode/coverage/libcov-core-small-custom.h:279)
- cov_term → writeNumber (inferred, unverified)

Notes on behavior and interactions
- Probes (cov_probe_v12) are lightweight and ensure the runtime is initialized before touching collection state.
- Before resetting or dumping, cov_check is used to validate the list integrity. On success it returns a negative count of objects (a convention used in this runtime); if corruption is found an error code is returned and error_report emits a message (only once).
- Dumping uses dumpPart / cov_dumpPart: a state machine that opens the destination file, writes a header, then repeatedly serializes records in chunks. This design supports partial/interruptible dumps and reduces large atomic writes.
- Concurrency: tryLockSpin implements a spin-acquire for the internal lock; callers coordinate via collection-in-progress flags (set_cov_collection_in_progress, clear) so only one dump/reset proceeds at a time.

External Dependencies
---------------------
What this cluster calls externally:
- System calls: getpid, open, write, close — used when generating a unique dump filename (pid), creating the output file, and performing I/O.
- init (external call points) — initialization may be driven from outside; cluster also calls its own init helper.
- dump_if_requested, dump — coverage API entry points used by external code to request dumps.
- e, now, value, RASSERT (listed in cross-cluster edges) — various utility/assertion/timing helpers are invoked by some control paths (inferred from cross-cluster call edges).

What calls into this cluster (external callers):
- Termination and shutdown flows (e.g., cov_term, main termination paths)
- Instrumented runtime points (probe insertion sites that call cov_probe_v12)
- External code that requests dumps: dump_if_requested, dump, write, close, init, cov_dumpData (as listed in entry/exit points)
- The cluster is visited by higher-level program flows identified as "main" and "ADD_HPM_OPCODE_HANDLER" in the cross-cutting flow analysis — i.e., normal program startup/termination and p-code handler insertion points.

Key Working Flows (high level)
------------------------------
- Runtime instrumentation: cov_probe_v12 is called frequently by instrumented p-code to mark coverage events. It lazily ensures initialization (init) and performs cheaply under locks/spin when necessary.
- Termination/dump flow: cov_term orchestrates shutdown time validation (cov_check), toggles collection flags, possibly resets data (cov_reset), formats numeric counters (formatNumber), and uses dumpPart/cov_dumpPart and write/open/close to serialize data to disk in chunks.
- Controlled dumping: External or internal triggers call dump_if_requested / dump to begin a dump; the state machine ensures partial writes and safe concurrency.

Additional notes
----------------
- Error reporting is intentionally conservative (first-error only) to avoid repeated diagnostics from rapid/intrusive events.
- The negative-return convention of cov_check should be treated carefully by callers (negative count indicates success, not failure).
- The chunked state-machine writer (dumpPart) is robust to partial writes and multiple invocations (useful for signal-safe or limited-buffer environments).

If you need a sequence diagram for a particular flow (e.g., probe → init → record, or cov_term → cov_check → dumpPart → write), tell me which flow and I will expand the mermaid diagram for that path.