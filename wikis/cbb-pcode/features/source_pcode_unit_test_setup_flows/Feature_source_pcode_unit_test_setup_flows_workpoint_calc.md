Feature Name
- Workpoint Power & PL4 Budget Calculation (source/pcode/unit_test_setup/flows/workpoint_calc)

Feature Description
- This feature provides the unit-test scaffolding for calculating power (dynamic, throttled and leakage) and for tracking PL4 (platform-level) power budgets across domains in the workpoint calculation flow. It implements:
  - power/current calculation wrappers that delegate to a mocked PowerCalculatorUT or utility objects, and
  - data structures and update logic to track domain budgets, constraint reasons, a consolidated PL4 budget, shared pools, and the effective/safe power limits used by the rest of the workpoint planner/tests.

Key Classes and Functions
- update (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_calc_data.h:15)  
  Implements power-budget tracking and updating behavior for domain budgets. Contains logic to record/merge constraint reasons and to compute effective and safe power limits for specific domains based on budgets, shared pools, and totals.

- get_safe (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_calc_data.h:41)  
  Defines/returns the aggregate PL4 budget structure (Pl4Budget_t) that consolidates domain-specific DomainPl4Budget_t entries, tracks shared pool resources, and enforces total system power limits used across workpoint calculations.

- calculate_dynamic_and_throttled_current (source/pcode/unit_test_setup/flows/workpoint_calc/power_calculator.h:46)  
  Wrapper that delegates the calculation of dynamic and throttled current to the mocked PowerCalculatorUT instance. It passes voltage, frequency, capacitance, and activity parameters to the underlying test utility.

- calculate_leakage_current (source/pcode/unit_test_setup/flows/workpoint_calc/power_calculator.h:50)  
  Calculates leakage current for a given voltage/temperature/params set by delegating to the underlying utility/PowerCalculatorUT's leakage routine. Encapsulates leakage_params_t usage.

- calculate_power (source/pcode/unit_test_setup/flows/workpoint_calc/power_calculator.h:55)  
  High-level routine that computes power given voltage and currents. Internally delegates to the lower-level current calculators (dynamic/throttled and leakage) and/or power utility functions.

- DomainPl4Budget_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_calc_data.h:20)  
  Struct representing a domain-specific PL4 budget: stores domain budget numbers, current consumption, reasons for constraints, and per-domain bookkeeping used by update().

- Pl4Budget_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_calc_data.h:47)  
  Aggregate struct representing the consolidated platform PL4 budget, combining DomainPl4Budget_t entries, a shared pool budget, and total budget caps.

- leakage_params_t (source/pcode/unit_test_setup/flows/workpoint_calc/power_calculator.h:12)  
  Parameter struct used by leakage calculation: captures temperature, base leakage, and other coefficients required by the leakage model.

- d2d_logical_wp_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_structs.h:134)  
  Logical workpoint struct for a D2D (device-to-device) domain used by the unit-test setup.

- memory_ss_logical_wp_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_structs.h:110)  
  Logical workpoint struct for memory subsystems.

- ccp_wp_data_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_structs.h:234)  
  CCP-specific workpoint data.

- ccp_logical_wp_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_structs.h:215)  
  CCP logical workpoint representation used by the budget and calculation logic.

- ice_logical_wp_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_structs.h:274)  
  ICE logical workpoint struct.

- ring_logical_wp_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_structs.h:255)  
  Ring-domain logical workpoint struct.

- ia_workpoint_t (source/pcode/unit_test_setup/flows/workpoint_calc/workpoint_structs.h:336)  
  IA workpoint struct (processor IA domain).

Local Interactions
- The most concrete internal call relationships captured in the cluster are:
  - calculate_power → calculate_dynamic_and_throttled_current (source/pcode/unit_test_setup/flows/workpoint_calc/power_calculator.h:55 → :46)
  - calculate_power → calculate_leakage_current (source/pcode/unit_test_setup/flows/workpoint_calc/power_calculator.h:55 → :50)

(approximate call graph)
```mermaid
sequenceDiagram
    title (approximate call graph)
    participant Power as calculate_power
    participant Dyn as calculate_dynamic_and_throttled_current
    participant Leak as calculate_leakage_current

    Power->>Dyn: compute dynamic/throttled current
    Power->>Leak: compute leakage current
```

- Other interactions that are present conceptually but not asserted by the provided call-edge list:
  - update manipulates DomainPl4Budget_t and Pl4Budget_t entries to merge constraint reasons and compute safe limits (inferred, unverified).
  - get_safe assembles Pl4Budget_t from per-domain DomainPl4Budget_t entries and shared pool info (inferred, unverified).
  - calculate_dynamic_and_throttled_current and calculate_leakage_current both delegate into mocked utility methods (MOCK_METHOD) or helper objects (inferred from function descriptions).

External Dependencies
- What this cluster calls (external):
  - MOCK_METHOD (test/mocking utilities) — used by the power-calculator wrappers to delegate into a mocked PowerCalculatorUT instance.
  - voltage (external voltage definitions/providers) — calculations require voltage inputs from other code or test fixtures.
  - calculate_power, calculate_leakage_current — referenced as external in cross-cluster interactions (some functions in this cluster also call or are called by similarly named external utilities; ensure correct linkage when composing with other clusters).

- Who calls into this cluster (external callers):
  - calculate_power (cross-cluster entry usage; there may be external harnesses that invoke the exposed calculate_power entry).
  - update (external test flows or orchestrators can invoke budget updates).
  - calculate_dynamic_and_throttled_current (may be called directly by external test harnesses or utilities).
  - calculate_leakage_current (can be called directly for isolated leakage checks).

Notes and Guidance for Developers
- This module is built as unit-test scaffolding: many calculation functions are thin wrappers around a mocked PowerCalculatorUT or utility layer. When modifying behavior, ensure mocks/stubs are updated so tests can inject expected responses.
- Budget update logic (update/get_safe) is the authoritative place to add new constraint reasons or to change how shared pools are accounted for — be careful to preserve merging semantics so tests remain deterministic.
- The call graph in this feature is intentionally small: calculate_power centralizes consumption computation and delegates current breakdowns to smaller helpers. Keep helpers pure and side-effect-free where possible to keep unit tests straightforward.