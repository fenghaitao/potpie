Feature Name
- source_pcode_drivers_test — Unit test suite for pcode driver components

Feature Description
- This cluster contains unit tests and test utilities for pcode driver components in the source/pcode/drivers module. The tests verify initialization and runtime behavior of power-management and thermal subsystems (ACM/DDET), package memory and semaphore handling, PCIe thermal/power state logic, workload classification logic from the Camarillo module, and crashlog payload generation for PCH power-down events. The test code configures and exercises mocked hardware/firmware interfaces to ensure that driver logic produces the expected values, flags, and state transitions without requiring real hardware.

Key Classes and Functions
- AcmTest (source/pcode/drivers/test/acm_test.cpp:13)
  - Test fixture for ACM-related tests. Inherits from testing::Test and ACMCalc and provides helpers and overrides to prepare the ACM calculation environment.
- SetUp (source/pcode/drivers/test/acm_test.cpp:23)
  - Fixture setup override that mocks GT enabled state, injects DDET parameters, and initializes DDET parameters used by ACM tests.
- TearDown (source/pcode/drivers/test/acm_test.cpp:18)
  - Fixture teardown override that allows known global mock objects to leak (suppress test-framework leak detection for these mocks).
- setup_inject_ddet_params (source/pcode/drivers/test/acm_test.cpp:16)
  - Helper that injects specific DDET parameters (TLO/THI, PLO/PHI arrays, calibration voltages, temperature points) into the ACM test environment.
- areEpsilonEqual (source/pcode/drivers/test/acm_test.cpp:32)
  - Template comparison utility used by ACM tests to assert approximate equality within a tolerance (epsilon).
- TEST_F (source/pcode/drivers/test/acm_test.cpp:105)
  - ACM test case that verifies correct initialization of DDET parameters (TLO/THI, PLO/PHI, calibration voltages and temperature points) and ensures values match expected results after initialization.
- SetUp (source/pcode/drivers/test/memory_test.cpp:27)
  - Memory-test fixture setup that configures default return values for mocked memory subsystem and package flow objects.
- TearDown (source/pcode/drivers/test/memory_test.cpp:19)
  - Memory-test teardown override that allows memory leaks for global mock objects to prevent false positives from test-framework leak detection.
- TEST_F (source/pcode/drivers/test/memory_test.cpp:35)
  - Memory test verifying memory availability logic and semaphore acquisition behavior under different MRC completion, PKGC entry, and package handoff states.
- ACTION(UpdateFlag) (source/pcode/drivers/test/memory_test.cpp:66)
  - Test utility action that sets assert_memory_err = true; used to simulate or force an error condition in the memory tests (registered with the mocking framework).
- TearDown (source/pcode/drivers/test/camarillo_test.cpp:14)
  - Teardown override that allows leaks for tscMock, reset_phase4, and global_config mock objects used by Camarillo tests.
- VerifyWLType (source/pcode/drivers/test/camarillo_test.cpp:20)
  - Helper to verify workload classification read from hardware matches an expected prediction and matches the last prediction sent by the Camarillo module.
- VerifySlowWLType (source/pcode/drivers/test/camarillo_test.cpp:28)
  - Similar helper specialized for verifying “slow” workload classification behavior.
- TEST_F (source/pcode/drivers/test/camarillo_test.cpp:38)
  - Camarillo test case for PCIe GenX TPS (Thermal and Power States) functionality that validates behavior based on reset phase status and interrupt flags.
- TEST_F (source/pcode/drivers/test/pch_test.cpp:16)
  - Unit test for crashlog_pmdown_test that verifies the correct crashlog payload bitmask is generated depending on VCCST / VCCSTG shutdown mask states.

Local Interactions
- Central test entrypoints (various TEST_F cases) orchestrate setup, mock injection, helper calls, and teardown for each area under test.
- Observed intra-cluster call relationships (approximate):
  - TEST_F → setup_inject_ddet_params (source/pcode/drivers/test/acm_test.cpp:16)
  - TEST_F → SetUp (appears across multiple fixtures: acm_test.cpp:23, memory_test.cpp:27)
  - TEST_F → TearDown (appears across multiple fixtures: acm_test.cpp:18, memory_test.cpp:19, camarillo_test.cpp:14)
  - TEST_F → areEpsilonEqual (source/pcode/drivers/test/acm_test.cpp:32)
  - TEST_F → VerifyWLType (source/pcode/drivers/test/camarillo_test.cpp:20)
  - TEST_F → VerifySlowWLType (source/pcode/drivers/test/camarillo_test.cpp:28)
  - TEST_F → ACTION(UpdateFlag) (source/pcode/drivers/test/memory_test.cpp:66)
  - TEST_F → crashlog_pmdown_test (inferred from pch_test usage; listed as external entry but exercised by test)
  - TEST_F → TEST_F (multiple entries indicate tests share fixtures/utilities or indirectly call shared test helpers; these are test-to-test/use-of-common helpers interactions and are reported as observed)
- (approximate call graph)
  - Mermaid sequence diagram (approximate call graph)
    - Note: the diagram below shows only direct call relationships listed above; any additional edges are inferred/unverified.
    - sequenceDiagram
      participant TF as TEST_F
      participant SI as setup_inject_ddet_params
      participant SU as SetUp
      participant TD as TearDown
      participant AE as areEpsilonEqual
      participant VW as VerifyWLType
      participant VSW as VerifySlowWLType
      participant ACT as ACTION(UpdateFlag)
      participant CL as crashlog_pmdown_test

      TF->>SI: invoke
      TF->>SU: fixture setup
      TF->>TD: fixture teardown
      TF->>AE: numeric comparisons
      TF->>VW: workload verification
      TF->>VSW: slow workload verification
      TF->>ACT: trigger test action
      TF->>CL: exercise crashlog payload generation (inferred)

External Dependencies
- This test cluster depends on and integrates with several external subsystems and APIs:
  - Mocking / test framework (Google Test / gMock) — used for TEST_F fixtures, ACTION, EXPECT/ASSERT usage, and leak suppression patterns.
  - MemorySubSystem — tests configure and assert behavior against the memory subsystem mock (memory availability, semaphores).
  - Package flow / PKGC objects — tests simulate package entry/exit and handoff flags.
  - Hardware/firmware interface helpers (read/write abstractions) — tests may call/write to simulated registers; listed external calls include write and get_data/get_is_enabled/resolves.
  - Cross-module helpers used by tests: ratio, issue_mca, resolve_is_enabled, request_semaphore, get_data, get_is_enabled (these are observed as external calls the tests rely on to simulate or verify hardware/firmware behavior).
- External callers into this cluster (as observed in the repository-wide call graph):
  - TearDown (test framework/runner coordinates teardown calls)
  - ACTION (test framework registers actions like UpdateFlag)
  - TEST_F (test runner invokes test cases)
  - crashlog_pmdown_test (pch_test is exercised by the test runner or other test utilities)
  - SetUp (test runner invokes setup for fixtures)

Notes and Testing Patterns
- Tests in this cluster:
  - Use fixture SetUp/TearDown overrides to inject mocks and to explicitly allow leaks for particular mock objects (this is an intentional test design decision to avoid false positives from leak checks).
  - Inject structured DDET parameters for ACM tests and use epsilon-based comparisons to validate floating-point or fixed-point calibration values.
  - Use ACTION macros in gMock to mutate test-scoped state (e.g., to simulate memory assertion conditions).
  - Validate bitmasks and payloads for crashlog scenarios, ensuring the correct shutdown mask bits propagate to the generated payload.
  - Verify workload classification behavior by comparing the “last prediction” value emitted by the Camarillo module against values read-from and written-to mocked hardware locations.

This cluster is primarily focused on validating driver-level logic via unit tests; it is organized around test fixtures and helpers that mock and assert correct behavior in the absence of real hardware.