Feature: source_pcode_unit_test_setup_flows
==========================================

Feature Name
------------
source_pcode_unit_test_setup_flows — Unit-test setup flows for pcode components

Feature Description
-------------------
This cluster contains small, focused helper classes and utility functions used to set up and exercise pcode logic in unit tests. It provides:

- Mockable interfaces and configuration helpers for heuristics (HGS), workload prediction, PLL control, and debug/DFX watchers.
- Utility math helpers for PLL fractional ratio calculations (used by DLVRPLL control unit tests).
- Thin wrappers that exercise trigger/action, condition evaluation, and MMIO write sequences for debug/watchers.
- Periodic/statistics and rebalancer data structures used by test scaffolding.

The components solve the problem of creating deterministic, testable stubs and utilities that let higher-level pcode unit tests inject behavior, verify interactions, and compute expected numeric values (PLL ratios, EWMA/MAD metrics, trigger logic outcomes) without depending on production hardware.

Key Classes and Functions
-------------------------
Note: Each entry shows the symbol and its source file with the approximate start line.

- register_transactions (source/pcode/unit_test_setup/flows/hgs_heuristics.h:13)
  - Implements HGSHeuristics test helpers and mock method definitions. Focuses on registering transaction/configuration for core steps, efficiency parking, and scaling factors.
  - Provides mockable behavior so unit tests can assert calls and configure return values.

- perform_ewma_and_save_in_value (source/pcode/unit_test_setup/flows/workload_predictor.h:33)
  - Public interface helper for WorkloadPredictor used in tests.
  - Defines workload type enums (idle, bursty, etc.), slow workload types, and a mock method declaration.

- perform_mad_and_save_in_value (source/pcode/unit_test_setup/flows/workload_predictor.h:43)
  - Complementary workload-prediction helper that computes MAD (median absolute deviation) based values and exposes a mock method to retrieve current workload classification.
  - Declares feature count constants and workload categories for deterministic unit tests.

- fmod (source/pcode/unit_test_setup/flows/dlvrpll_control.h:46)
  - Utility function used in PLL fractional math (floating-point modulo). Used by calc_frac_ratio to compute fractional parts of PLL ratios.
  - Exposed in test code so PLL math can be validated in isolation.

- uint_round (source/pcode/unit_test_setup/flows/dlvrpll_control.h:47)
  - Integer rounding helper used by PLL ratio computation and unit tests that verify rounding behavior.

- calc_frac_ratio (source/pcode/unit_test_setup/flows/dlvrpll_control.h:58)
  - Computes fractional PLL ratio values; calls fmod and uint_round to compute ratio components. Central to DLVRPLL unit tests that verify SSC/RFI behavior and frequency hopping config.

- read (source/pcode/unit_test_setup/flows/dfx_watcher.h:54)
  - Declares the DebugWatcher read flow. Manages variable and sideband watchers, trigger logic configuration, edge-detection and repeat semantics for hardware debug testing.
  - Supplies hooks that tests use to assert the sequence of reads and trigger conditions.

- calculate_min_max (source/pcode/unit_test_setup/flows/dfx_watcher.h:56)
  - Helper that computes min/max values across watched samples. Integrates trigger/enable checks by calling evaluate_condition and also invokes read to fetch sample(s).
  - Parts of this helper are used to emulate hardware sideband aggregation and validate watcher logic.

- run_trigger_action (source/pcode/unit_test_setup/flows/dfx_utils.h:14)
  - Executes a trigger action used in tests for performance or debug analysis scenarios. Often called after write_mmio to validate side effects.

- evaluate (source/pcode/unit_test_setup/flows/dfx_utils.h:38)
  - Evaluates a boolean condition given an enable flag and condition logic; used by watcher/trigger helpers.

- evaluate_condition (source/pcode/unit_test_setup/flows/dfx_utils.h:37)
  - Abstract virtual used by watcher helpers; concrete test doubles implement evaluation logic to control trigger outcomes.

- write_mmio (source/pcode/unit_test_setup/flows/dfx_utils.h:45)
  - Simulates MMIO writes in tests; it drives downstream evaluation and trigger actions (calls run_trigger_action, evaluate_condition, evaluate).
  - Central place for asserting that writes produce expected evaluation and trigger invocation patterns.

- CoreTelemetry (source/pcode/unit_test_setup/flows/periodic_statistic_update.h:6)
  - Struct containing telemetry fields used by periodic statistic update test helpers.

- PeriodicStatisticUpdate (source/pcode/unit_test_setup/flows/periodic_statistic_update.h:72)
  - Struct and helpers used to emulate periodic statistic collection/update flows in tests.

- AllocatedPl4_t (source/pcode/unit_test_setup/flows/pl4_rebalancer.h:12)
  - Small POD used in rebalancer unit tests to represent allocated PL4 entries.

Local Interactions
------------------
This cluster is small and tightly connected. Known internal call relationships (from call-graph data):

- calc_frac_ratio → fmod
- calc_frac_ratio → uint_round
- perform_mad_and_save_in_value → perform_ewma_and_save_in_value
- calculate_min_max → evaluate_condition
- calculate_min_max → evaluate_condition (duplicate call path observed)
- calculate_min_max → read
- write_mmio → run_trigger_action
- write_mmio → evaluate_condition
- write_mmio → evaluate
- write_mmio → evaluate_condition (duplicate call path observed)
- write_mmio → run_trigger_action (duplicate in data; summarized above)

(approximate call graph)
sequenceDiagram (approximate call graph)
    participant calc_frac_ratio
    participant fmod
    participant uint_round
    participant perform_mad_and_save_in_value
    participant perform_ewma_and_save_in_value
    participant calculate_min_max
    participant read
    participant evaluate_condition
    participant write_mmio
    participant run_trigger_action
    participant evaluate

    calc_frac_ratio->>fmod: compute fractional part
    calc_frac_ratio->>uint_round: rounding step
    perform_mad_and_save_in_value->>perform_ewma_and_save_in_value: reuse EWMA helper
    calculate_min_max->>evaluate_condition: check enable/trigger
    calculate_min_max->>read: fetch samples
    write_mmio->>evaluate_condition: pre/post-condition checks
    write_mmio->>evaluate: evaluate conditional logic
    write_mmio->>run_trigger_action: fire trigger action

Notes:
- Some duplicated edges in the call data were consolidated above.
- Relationships not listed are marked "(inferred, unverified)" if used elsewhere; the diagram shows only asserted edges.

External Dependencies
---------------------
This cluster has lightweight external surface interactions.

External callers into this cluster (entry points):
- run_trigger_action (external tests / harness call into DFX utilities)
- uint_round (called by external PLL math verification tests)
- evaluate (entry for conditional evaluation harness)
- evaluate_condition (abstract interface invoked by watcher flows)
- write_mmio (test harness simulating MMIO)
- calculate_min_max (used by external test scenarios that validate min/max aggregation)
- register_transactions (invoked by test harness to register HGS configuration)
- read (watcher/DFX read entry used by tests)

This cluster calls out to / depends on (external symbols referenced):
- operator, ratio, val, value — small value/operator helpers used by math and comparison utilities (these are lightweight helpers in other clusters; exact implementations live outside)
- evaluate_raw — a raw evaluation helper used by evaluate/evaluate_condition implementations
- run_trigger_action — used both as an entry point and called by write_mmio
- uint_round — used by calc_frac_ratio (also listed as an entry point)
- MOCK_METHOD — many headers declare MOCK_METHOD stubs to be filled by test doubles (gmock) in unit tests
- evaluate_condition & evaluate — the cluster both implements and consumes these abstract evaluation facilities in different objects

Testing / Mocks
---------------
- Several headers declare MOCK_METHOD macros (WorkloadPredictor, DLVRPLL control interfaces, HGSHeuristics) to allow gmock-based unit tests to inject and assert behavior.
- The cluster is designed to be used from unit tests that instantiate test doubles, configure expected interactions, and validate numeric outputs (PLL ratios, EWMA/MAD results, trigger sequences).

Implementation Notes / Guidance
------------------------------
- The DLVRPLL math helpers (fmod, uint_round, calc_frac_ratio) should be tested with representative fractional and boundary cases (0, 1/2, near-integer rounding).
- WorkloadPredictor helpers provide both EWMA and MAD paths — unit tests should assert that perform_mad_and_save_in_value delegates to perform_ewma_and_save_in_value where expected.
- When testing watcher flows, stub evaluate_condition to deterministically drive calculate_min_max and write_mmio into the branches you need to assert.
- Because many functions are thin and focused on testability, prefer using the provided mock hooks (MOCK_METHOD) rather than reimplementing behavior in tests.

If you need a call-expanded diagram including inferred/secondary relationships or a mapping to specific test files that consume these helpers, I can generate that as a follow-up.