Feature Name
- source_pcode_mailbox_bios_test

Feature Description
- This cluster contains unit-test scaffolding for BIOS mailbox p-code handling logic. The tests prepare and initialize mailbox command structures and test fixtures used to exercise lock/unlock BIOS mailbox paths. The test SetUp/TearDown code ensures a predictable starting state for each test (initial command contents and default return codes), and configures mock lifetime behaviour (AllowLeak) for the ccp_manager mock so GoogleMock does not report leaks as test failures.

Key Classes and Functions
- BiosMbxTest (source/pcode/mailbox/bios/test/lock_bios_mbx_test.cpp:78)
  - Test fixture class that inherits from testing::Test. Used to group lock-related mailbox tests and to provide per-test setup/teardown.
- BiosMbxTest (source/pcode/mailbox/bios/test/unlock_bios_mbx_test.cpp:77)
  - Equivalent test fixture for unlock-related mailbox tests (separate translation unit).
- SetUp (source/pcode/mailbox/bios/test/lock_bios_mbx_test.cpp:79)
  - Per-test setup for the lock tests. Allows leaks on the ccp_manager mock and initializes a command structure with default values. It sets the command return code to ILLEGAL_COMMAND to force deterministic handling in the subject-under-test.
- SetUp (source/pcode/mailbox/bios/test/unlock_bios_mbx_test.cpp:78)
  - Per-test setup for the unlock tests. Initializes the command structure with zero values for all fields and sets the return code to ILLEGAL_COMMAND to prepare the test state.
- TearDown (source/pcode/mailbox/bios/test/unlock_bios_mbx_test.cpp:94)
  - Per-test teardown for the unlock tests. Calls testing::Mock::AllowLeak(&ccp_manager) to prevent the mock framework from reporting mock-object leaks when running tests.

Local Interactions
- The test files in this cluster establish simple, deterministic setup/teardown sequencing for each test case. From the available intra-cluster call graph:
  - TearDown → SetUp
  - TearDown → SetUp
  - SetUp → SetUp
- The above edges are derived from the reported intra-cluster call graph and reflect observed relationships in the test scaffolding. (Any additional call relationships would be inferred and are not asserted here.)

(approximate call graph)
```mermaid
sequenceDiagram
  participant LockSetUp as SetUp (lock_bios_mbx_test.cpp:79)
  participant UnlockSetUp as SetUp (unlock_bios_mbx_test.cpp:78)
  participant Tear as TearDown (unlock_bios_mbx_test.cpp:94)

  Tear ->> LockSetUp: calls (observed)
  Tear ->> UnlockSetUp: calls (observed)
  LockSetUp ->> UnlockSetUp: calls (observed)
```

Notes:
- The call edges in this diagram are taken from the provided intra-cluster call graph. The real test execution order is determined by the test runner (gtest) and individual test cases; the diagram is illustrative of observed/test-internal call relationships rather than a canonical runtime flow.

External Dependencies
- Incoming callers (external code that may invoke or reference these test fixtures):
  - SetUp (external caller) — this cluster is a target for test runner setup hooks
  - TearDown (external caller)
- Outgoing calls (things this cluster interacts with externally):
  - PStates (inferred, unverified)
  - MemorySubSystem (inferred, unverified)
  - TearDown (external / cross-cluster)
  - EventLogger (inferred, unverified)
  - Mailbox (inferred, unverified)
  - SetUp (external / cross-cluster)
- Mocks and testing framework:
  - GoogleTest / GoogleMock: tests inherit from testing::Test and use testing::Mock::AllowLeak(&ccp_manager) to suppress mock-leak checks for the ccp_manager mock.

Implementation Notes and Rationale
- Initializing command structures to zero or default states and forcing a known return code (ILLEGAL_COMMAND) gives tests a consistent baseline for exercising error handling and control paths in the mailbox p-code handlers.
- Allowing leaks on the ccp_manager mock in both SetUp/TearDown prevents the mock framework from failing tests due to intentional lifetime differences between tests and global/shared mocks. This is an explicit decision in the test scaffolding to avoid brittle test failures caused by mock lifetime mismatches.