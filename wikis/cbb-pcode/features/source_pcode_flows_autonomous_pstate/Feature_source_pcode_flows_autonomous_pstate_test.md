Feature: source_pcode_flows_autonomous_pstate_test
==================================================

Feature Name
------------
Autonomous P-state (APS) Flow Tests

Feature Description
-------------------
This cluster contains unit tests that exercise and validate the Autonomous P-state (APS) flow logic implemented in the pcode flows. The tests simulate system telemetry, mock configuration and hardware interactions, and assert correct APS behavior under controlled conditions. Key behaviors tested include:

- APS configuration updates and use of CCP (core control processor) configuration.
- Core residency calculation and use of residency to select frequency ratios.
- Energy Performance Preference (EPP) smoothing logic across iterations.
- Ratio selection for one-core and multi-core scenarios based on telemetry and residency data.

The test suite uses Google Test/Google Mock to isolate flow logic and to inject telemetry/hardware register values (e.g., EPP writes) so the APS algorithms can be verified deterministically.

Key Classes and Functions
-------------------------
- ACTION (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:25)  
  A test ACTION helper named Mirror that simply returns its first argument (used to forward values from mocks). Declared as ACTION(Mirror){return arg0;}

- ApsTest (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:27)  
  class ApsTest : public testing::Test { ... }  
  Test fixture that groups setup/teardown logic and shared utilities for the APS tests.

- TearDown (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:28)  
  TearDown method for the ApsTest fixture. It configures mock objects to allow intentional leaks (e.g., global mocks such as event_manager) so that Google Mock does not report false positives during test teardown.

- SetUp (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:36)  
  SetUp method for the ApsTest fixture. It defines default behaviors and return values for mock objects (for example ccp_cfg, tscMock, event_manager) to simulate system configuration and hardware interactions used by the APS flow under test.

- setDepStub (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:53)  
  Helper that configures mock telemetry inputs for a test: populates SoCTelemetry and CoreTelemetry values and writes EPP values to a mocked hardware register. Used to set up the telemetry/state that downstream APS logic consumes.

- TEST_F (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:72)  
  A primary test case that verifies the overall APS flow. It exercises configuration updates, residency calculation, ratio selection, and EPP smoothing logic under specific telemetry conditions.

- one_core_aps (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:107)  
  Test helper/logic which initializes an autonomous descriptor, drives the EPP smoothing loop to force a specific EPP value, and asserts that the APS ratio selection for a one-core scenario matches the expected ratio.

- target (source/pcode/flows/autonomous_pstate/test/aps_test.cpp:216)  
  Unit test that focuses on autonomous power management logic for computing core descriptors and selecting frequency ratios based on residency and core activity (coverage of residency -> ratio mapping logic).

Local Interactions
------------------
This cluster is primarily a set of unit tests and helper utilities. The intra-cluster call relationships (from the provided call graph) are:

- TEST_F → ACTION (approximate)
- TEST_F → SetUp
- TEST_F → TearDown
- TEST_F → setDepStub
- TEST_F → one_core_aps
- TEST_F → target

(approximate call graph)
Note: relationships shown are limited to the provided intra-cluster edges. Other interactions between helpers/tests are possible but labeled "(inferred, unverified)" if not explicitly present in the call edges above.

Mermaid sequence diagram (approximate call graph)
```mermaid
sequenceDiagram
  participant TEST_F
  participant ACTION
  participant SetUp
  participant TearDown
  participant setDepStub
  participant one_core_aps
  participant target

  TEST_F ->> SetUp: invoke fixture setup
  TEST_F ->> setDepStub: prepare telemetry & registers
  TEST_F ->> one_core_aps: run one-core APS scenario
  TEST_F ->> target: run residency/ratio target test
  TEST_F ->> ACTION: use Mirror action in mocks (approx.)
  TEST_F ->> TearDown: invoke fixture teardown
```

External Dependencies
---------------------
This test cluster depends on several external symbols and behaviors (calls it makes out of the test cluster), and is itself exercised by external test runners (Google Test). The notable external dependencies and cross-cluster interactions are:

Calls made by this cluster (external functions invoked by tests / helpers):
- result (external) (inferred, used by APS flow under test)
- signal_event (external) (inferred)
- get_ccp_type_by_ccp_id (external) (used to query CCP type)
- get_ccp_aps_ratio (external) (used to read CCP APS ratio)
- write (external) (writes to hardware register(s) / mocked register access)
- sample_tsc (external) (timestamp counter sampling via tscMock)
- calc_ratio (external) (APS ratio calculation helper)
- calc_core_residency_tx (external) (residency calculation helper)
- get_coremask_by_ccp_id (external) (query core mask for CCP)
- SetUp (external) (the test fixture SetUp is invoked by the Google Test framework)

Callers into this cluster (external callers that may trigger tests or helpers):
- The Google Test runner executes TEST_F test cases.
- Other test harness code may construct or invoke ApsTest fixture methods (SetUp, TearDown) through the testing framework.
- The test ACTION helper may be referenced by mock configurations in other test code.

Notes and Testing Focus
-----------------------
- The tests intentionally mock and control telemetry values (SoCTelemetry and CoreTelemetry) and hardware register writes (EPP) to validate APS behavior deterministically.
- EPP smoothing is exercised by writing forced EPP values and iterating the smoothing logic until the internal smoothed value converges to the target; the tests then validate the derived ratio.
- Residency calculations are validated by supplying known telemetry and asserting the mapping from residency values to the frequency ratio selection.

This feature page documents the purpose and structure of the APS flow unit tests so maintainers and contributors can understand what is being validated, how the tests are arranged, and what external behavior the tests depend upon.