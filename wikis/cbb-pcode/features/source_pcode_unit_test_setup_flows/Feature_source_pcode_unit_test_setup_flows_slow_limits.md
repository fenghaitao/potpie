Feature Name
- source_pcode_unit_test_setup_flows_slow_limits

Feature Description
- This cluster contains lightweight types and configuration containers used by the "slow limits" unit-test flows in the pcode unit test setup. The feature provides structures to describe TDC (time-to-digital converter) configuration parameters for VR monitoring and numeric ratio limits used by slow-limit test flows. It is intended to centralize data definitions that tests use to parameterize and validate slow-control and limit-checking behavior.

Key Classes and Functions
- VrTdcConfigParams (source/pcode/unit_test_setup/flows/slow_limits/vr_tdc.h:36)
  - Purpose: Encapsulates TDC-related configuration parameters used by VR (voltage regulator) test flows. This struct is the place to store per-VR TDC configuration that unit tests feed into the slow-limits flow code.
  - Typical use: Constructed by test setup code and passed into flow logic that emulates or validates TDC measurements and timing behavior for slow-limit checks.

- ratio_limits_t (source/pcode/unit_test_setup/flows/slow_limits/slow_limits.h:9)
  - Purpose: Represents numeric ratio thresholds (limits) used by the slow-limits checks. This struct holds the acceptance or warn/fail thresholds that the tests or logic compare measurement ratios against.
  - Typical use: Populated in test fixtures or setup code to express lower/upper bounds for ratio-based limit checking in the slow-flows.

Local Interactions
- Summary: No intra-cluster call edges were detected for this cluster. The two structs above act as data containers; they do not have detected internal call relationships to other objects in this cluster.
- (approximate call graph)
  - Mermaid (approximate call graph)
    - Note: The following graph shows the identified nodes only. No call edges were detected between them.
    - graph LR
      A[VrTdcConfigParams\n(source/pcode/unit_test_setup/flows/slow_limits/vr_tdc.h:36)]
      B[ratio_limits_t\n(source/pcode/unit_test_setup/flows/slow_limits/slow_limits.h:9)]
- Inferred relationships (unverified):
  - Tests or flow code elsewhere likely construct instances of VrTdcConfigParams and ratio_limits_t and pass them into slow-limit flow routines. Those flows are outside this cluster and are not represented in the detected intra-cluster graph.

External Dependencies
- What this cluster depends on (inferred / typical):
  - Unit test harness / pcode unit test infrastructure: the runtime and test scaffolding that runs flows and supplies measurements.
  - VR / TDC abstractions and drivers (hardware- or simulation-layer): code that produces TDC values or simulates VR behavior for which VrTdcConfigParams provides configuration.
  - Slow-limits flow logic (outside this cluster): algorithms that perform limit checking using ratio_limits_t thresholds.
  - Common types and utilities from the codebase (e.g., numeric types, logging), as needed by the flow implementations that consume these structs.

- What calls into this cluster (inferred / typical):
  - Unit tests for slow-limit flows: test setup code will instantiate and fill VrTdcConfigParams and ratio_limits_t to parameterize test cases.
  - Flow/wrapper code in the pcode test setup that implements the slow-limits checks: these consumers read the structs to drive comparisons and decision logic.

Files and Locations
- source/pcode/unit_test_setup/flows/slow_limits/vr_tdc.h (VrTdcConfigParams defined at line 36)
- source/pcode/unit_test_setup/flows/slow_limits/slow_limits.h (ratio_limits_t defined at line 9)

Notes and Guidance
- The cluster is intentionally small and data-focused. When extending slow-limit behaviors, prefer keeping configuration in these POD-like structs and avoid embedding behavior in them — this keeps unit-test wiring simple and testable.
- Because no calls were detected between members of this cluster, review consumers (tests and flow implementations) across the codebase to see where and how these structs are passed; those call sites are the primary places to modify behavior or extend configuration.