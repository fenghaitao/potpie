Feature: source_pcode_unit_test_setup_kernel
==========================================

Feature Name
------------
Unit-test kernel support for pcode — mockable time, CPU and flow helpers

Feature Description
-------------------
This cluster provides unit-test scaffolding used by the pcode tests to emulate low-level kernel behavior that real firmware would provide. It includes:

- A TSC/XTAL time abstraction with wrapper functions that forward to a TSCMock for sampling, conversions and delta calculations (so tests can deterministically control time).
- Minimal Xtensa CPU environment helpers (cycle counter simulation and basic initialization points used by tests).
- A tiny "flow" lifecycle interface used by test flows to register transactions and perform post-reset and general initialization.
- Error-helper utilities that generate compact ids from filename and line information for deterministic assertion/error reporting in tests.

These components let higher-level tests exercise time-dependent and lifecycle-dependent code without requiring real hardware.

Key Classes and Functions
-------------------------
(Each entry shows name and source location)

- xtal_to_tsc (source/pcode/unit_test_setup/kernel/tsc.h:87)  
  Inline wrappers in the TSC namespace that convert XTAL units into TSC units via a tscMock implementation.

- sample_tsc (source/pcode/unit_test_setup/kernel/tsc.h:100)  
  Wrapper to sample the TSC value. Delegates to the TSCMock. (Partial/duplicate segment in the header.)

- tsc_to_sec (source/pcode/unit_test_setup/kernel/tsc.h:101)  
  Conversion helpers to translate TSC ticks into seconds, delegating to the mock.

- sample_xtal (source/pcode/unit_test_setup/kernel/tsc.h:109)  
  Sample XTAL time wrapper that forwards to TSCMock; used together with TSC sampling to compute deltas.

- usec_to_tsc (source/pcode/unit_test_setup/kernel/tsc.h:133)  
  Convert microseconds into TSC ticks via the TSCMock.

- generate_filename_id (source/pcode/unit_test_setup/kernel/error_handler.h:169)  
  constexpr-like helper that generates a compact compile-time hash id from a filename string for tracking error locations.

- xtal_to_sec (source/pcode/unit_test_setup/kernel/tsc.h:161)  
  Convert XTAL units into seconds through the mock conversion helpers.

- get_time_delta_save_last_tsc (source/pcode/unit_test_setup/kernel/tsc.h:164)  
  Compute time delta between samples while saving the last sampled TSC; internally uses xtal<->tsc/sample helpers.

- register_transactions (source/pcode/unit_test_setup/kernel/flow.h:7)  
  Virtual interface: allows derived flow classes in tests to register transactions/operations the flow will perform.

- post_reset_init (source/pcode/unit_test_setup/kernel/flow.h:9)  
  Virtual step called immediately after a simulated reset -- a lifecycle hook for test flows.

- init (source/pcode/unit_test_setup/kernel/flow.h:11)  
  General initialization virtual method for flows; provided as an empty/default override point used by mocks.

- get_ccount (source/pcode/unit_test_setup/kernel/xtensa.h:15)  
  Simulated CPU cycle counter helper. Returns a randomized/incremented value so tests can exercise time-dependent code that reads CCOUNT.

- init (source/pcode/unit_test_setup/kernel/xtensa.h:8)  
  Microcontroller/CPU environment initialization helper used by tests to bootstrap exception/interrupt handling and other platform setup.

- enable_uc_single_error_correction (source/pcode/unit_test_setup/kernel/xtensa.h:9)  
  Helper called during init to emulate enabling of single-error correction and basic handler setup.

- generate_assert_id (source/pcode/unit_test_setup/kernel/error_handler.h:187)  
  Creates a compact 32-bit assertion id combining a shortened filename hash and line number for deterministic assertion identifiers.

Local Interactions
------------------
This cluster is organized around the TSC/XTAL mock wrappers and flow lifecycle hooks. Important intra-cluster call relationships (approximate):

- setup_interrupt_handlers → init (xtensa.h:8) (inferred, unverified)
- setup_interrupt_handlers → enable_uc_single_error_correction (xtensa.h:9) (inferred, unverified)
- setup_interrupt_handlers → get_ccount (xtensa.h:15) (inferred, unverified)
- setup_interrupt_handlers → sleep_forever (inferred, unverified)
- setup_interrupt_handlers → sleep_until_interrupt (inferred, unverified)
- setup_interrupt_handlers → get_exception_pc (inferred, unverified)
- setup_interrupt_handlers → setup_exception_handlers (inferred, unverified)

- init (flow.h:11) → register_transactions (flow.h:7)
- init (flow.h:11) → post_reset_init (flow.h:9)
- init (flow.h:11) → init (xtensa.h:8) (shows test bootstrap calling lower-level init; inferred)

- get_time_delta_save_last_tsc (tsc.h:164) → xtal_to_tsc (tsc.h:87)
- get_time_delta_save_last_tsc (tsc.h:164) → sample_tsc (tsc.h:100)
- get_time_delta_save_last_tsc (tsc.h:164) → tsc_to_sec (tsc.h:101)
- get_time_delta_save_last_tsc (tsc.h:164) → sample_xtal (tsc.h:109)
- get_time_delta_save_last_tsc (tsc.h:164) → usec_to_tsc (tsc.h:133)
- get_time_delta_save_last_tsc (tsc.h:164) → xtal_to_sec (tsc.h:161)

(approximate call graph)
Note: arrows indicate call direction. Labelled "(inferred, unverified)" where the relationship is drawn from the provided call-edge list but not from concrete code paths in this summary.

sequenceDiagram
    participant S as setup_interrupt_handlers
    participant I as init (flow.h)
    participant R as register_transactions
    participant P as post_reset_init
    participant X as init (xtensa.h)
    participant E as enable_uc_single_error_correction
    participant C as get_ccount
    participant T as get_time_delta_save_last_tsc
    participant t1 as sample_tsc
    participant t2 as sample_xtal
    S->>X: init() (inferred, unverified)
    S->>E: enable_uc_single_error_correction() (inferred, unverified)
    S->>C: get_ccount() (inferred, unverified)
    I->>R: register_transactions()
    I->>P: post_reset_init()
    T->>t1: sample_tsc()
    T->>t2: sample_xtal()

External Dependencies
---------------------
What calls into this cluster (external callers):
- init (external test bootstrap)
- sample_tsc, xtal_to_tsc (higher-level test helpers)
- setup_exception_handlers, setup_interrupt_handlers (test harness code)
- sec_duration_to_tsc, _issue_rassert_mca, generate_assert_id (test/error helpers)
- sleep_until_interrupt, action (test control code)

What this cluster calls externally:
- now (time source used by some mocks)
- init (lower-level or external initialization in the test harness)
- sample_tsc / xtal_to_tsc (mock dispatch can invoke user-provided implementations)
- setup_exception_handlers (external helper to wire in exception handling)
- t (generic time helpers)
- sleep_until_interrupt / sleep_forever (test harness control functions)
- MOCK_METHOD (test mocking utilities)
- xtal_to_sec (time unit conversion utilities)

Notes and Usage
---------------
- The tsc.h wrappers are intentionally thin and delegate all real behavior to a tscMock object so unit tests can deterministically simulate and advance time without touching hardware.
- The flow.h interface is intentionally minimal and designed to be implemented by tests or mocks; it defines lifecycle hooks used by test flows.
- Error handler helpers (generate_filename_id, generate_assert_id) create compact identifiers suitable for comparing expected assertion/events in unit tests.
- Xtensa helpers emulate only a few low-level behaviors (CCOUNT and basic init) sufficient for tests that read cycle counters or rely on a boot/init sequence.

This feature is targeted at test authors who need deterministic timing, predictable lifecycle stages, and compact error identifiers when exercising pcode logic in a host-based or simulated environment.