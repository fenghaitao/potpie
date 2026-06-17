Feature Name
- source_pcode_flows_sapm_test

Feature Description
- This cluster contains unit tests and test scaffolding for the SAPM (Sampled Activity Power Monitoring) pcode flow. Its purpose is to validate SAPM-related logic (e.g., configuration comparison, alpha calculation, and scheduling behavior for CCPs) by setting up controlled test environments and mocking external/hardware interactions (register writes, HPM messages, CCP/core mappings). The tests exercise the SAPM code paths that depend on hardware state and timing, ensuring correctness of calculations and scheduling decisions.

Key Classes and Functions
- SapmTest (source/pcode/flows/sapm/test/sapm_test.cpp:25)
  - test fixture class: class SapmTest : public testing::Test, public Sapm
  - Holds test-local state and provides SetUp/TearDown hooks and helper utilities used by the unit tests.

- SetUp (source/pcode/flows/sapm/test/sapm_test.cpp:27)
  - Initializes the test environment for each test case.
  - Actions: enables dynamic power switching (DPS) behavior, sets the average time-window register used by SAPM, and establishes default mock behavior for periodic statistics updates so tests have consistent baseline behavior.

- TearDown (source/pcode/flows/sapm/test/sapm_test.cpp:35)
  - Cleans up after each test.
  - Actions: marks mocked objects as allowed to leak to avoid false-positive memory-leak detections produced by the test mocks during teardown.

- schedule_first_ccp_only (source/pcode/flows/sapm/test/sapm_test.cpp:45)
  - A test helper that sets up precise mock expectations for CCP configuration reads/writes and for reported HPM messages. It then triggers a sequence of transactions to emulate runtime behavior and validate that the scheduler selects/schedules the first CCP as expected.
  - Used to validate scheduling behavior under controlled CCP/HPM conditions.

- cmp_config (source/pcode/flows/sapm/test/sapm_test.cpp:61)
  - Compares two SAPM configuration objects in tests.
  - Verifies equality of counters, accumulator fields, and computed averages (asserting expected consistency between configurations).

- TEST_F (unit case) (source/pcode/flows/sapm/test/sapm_test.cpp:76)
  - A GoogleTest unit test case that verifies the calc_alpha function.
  - The test enumerates combinations of 4-bit exponent and 4-bit mantissa values and validates that calc_alpha computes expected alpha values over the sample space.

Local Interactions
- Entry points used by external test harnesses:
  - SetUp (called before each test)
  - TearDown (called after each test)
  - TEST_F (the unit test body that drives SetUp/TearDown and helpers)

- Intra-cluster call relationships (approximate):
  - TEST_F → SetUp
  - TEST_F → TearDown
  - TEST_F → schedule_first_ccp_only
  - TEST_F → cmp_config

(approximate call graph)
- Mermaid sequence diagram (internal-only edges are asserted exactly as provided; no extra internal edges are presumed):
  sequenceDiagram
    participant TEST_F
    participant SetUp
    participant schedule_first_ccp_only
    participant cmp_config
    participant TearDown

    TEST_F->>SetUp: calls
    TEST_F->>schedule_first_ccp_only: calls
    TEST_F->>cmp_config: calls
    TEST_F->>TearDown: calls

External Dependencies
- Functions / services this cluster calls externally (these represent mocked or production APIs used by the tests):
  - write (external) — used to write registers or configuration values (inferred, unverified)
  - init (external) — initialization routine for the SAPM/module under test (inferred, unverified)
  - get_all_ccp_with_enabled_cores_mask (external) — get a list/mask of CCPs with enabled cores; used to set expectations about enabled CCPs (inferred, unverified)
  - report_hpm_tx (external) — inject or simulate HPM transaction messages to the test harness (inferred, unverified)
  - get_coremask_by_ccp_id (external) — map CCP id → core mask; used in scheduling logic (inferred, unverified)
  - set_socket_epb (external) — set per-socket EPB/energy-per-bucket or related register (inferred, unverified)
  - write_to_ccpid (external) — write configuration/state to a given CCP id (inferred, unverified)
  - ccp_id_to_compressed_ccp_id (external) — translate CCP id to compressed index used by SAPM (inferred, unverified)
  - set_field (external) — helper for writing bitfields into registers (inferred, unverified)

- External callers into this cluster
  - TEST_F (the test runner/test case) — triggers SetUp, calls test helpers, then TearDown
  - SetUp and TearDown are the lifecycle entry/exit points invoked by the test runner (GoogleTest framework) for each test case

Notes and Intent
- The tests are focused on verifying algorithmic correctness (calc_alpha), configuration comparison semantics (cmp_config), and scheduling decisions under mocked hardware conditions (schedule_first_ccp_only).
- Most interactions with hardware or platform services are mocked; the tests set explicit expectations on those mocks so that the behavior of SAPM code can be validated deterministically without real hardware.
- The cluster is small and test-focused: the primary consumers are unit tests, and the primary external dependencies are register/hardware accessors and message-injection helpers that are mocked in the test harness.