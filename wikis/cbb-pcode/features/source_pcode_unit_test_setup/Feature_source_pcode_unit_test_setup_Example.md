Feature: source_pcode_unit_test_setup_Example
===========================================

Feature Name
------------
source_pcode_unit_test_setup_Example — Unit test scaffolding and example tests for pcode source setup

Feature Description
-------------------
This cluster provides a set of unit-test scaffolding and example tests used to validate register IO and system-bus (SB) access helpers and to demonstrate/test use of GoogleMock-based stubbing inside the test harness.

It contains:
- Focused unit tests for low-level IO register access (read/write, direct access, field/data matching).
- Tests for system-bus register access (read/write and message transmission verification).
- An example test fixture that demonstrates creating a fake/SUT, declaring mock methods, configuring return values, exercising the SUT, and cleaning up mocks. This example shows how to stub behavior (via MOCK_METHOD) and how to assert both the mock and SUT return the expected results.

This feature solves:
- Verifying correctness of register access helpers and SB messaging in isolation.
- Demonstrating a repeatable pattern for writing unit tests that need mocked dependencies and cleanup in the test harness.

Key Classes and Functions
-------------------------
Each entry shows the symbol and its source location (file_path:start_line).

- TEST (IO access)
  - `TEST` (source/pcode/unit_test_setup/Example/io_access_test.cpp:6)
    - Tests IO register access operations: read/write semantics, direct IO access helpers, and verification of field/data matching for hardware registers.

- TEST (SB access)
  - `TEST` (source/pcode/unit_test_setup/Example/sb_access_test.cpp:5)
    - Tests system-bus register access operations: read/write functionality and message transmission verification.

- ExampleTest (test fixture)
  - `ExampleTest` (source/pcode/unit_test_setup/Example/example_test.cpp:22)
    - A Google Test fixture class used to structure example unit tests. Provides a `TearDown()` override to manage mock objects.

- Sut (simple system-under-test wrapper)
  - `Sut` (source/pcode/unit_test_setup/Example/example_test.cpp:17)
    - A small struct that proxies calls to a `doc` object (the thing being mocked/used inside the test).

- get_result (Sut forwarding)
  - `get_result` (source/pcode/unit_test_setup/Example/example_test.cpp:18)
    - `int get_result() { return doc.get_result(); }` — forwards to the `doc` dependency.

- get_result_with_param (Sut forwarding)
  - `get_result_with_param` (source/pcode/unit_test_setup/Example/example_test.cpp:19)
    - `int get_result_with_param(int param) { return doc.get_result_with_param(param); }` — forwards to the `doc` dependency with a parameter.

- MOCK_METHOD declarations (test double interface)
  - `MOCK_METHOD` (source/pcode/unit_test_setup/Example/example_test.cpp:9)
    - Example mock method declarations:
      - `MOCK_METHOD(int, get_result, (), ());`
      - `MOCK_METHOD(int, get_result_with_param, (int));`

- TearDown (test cleanup)
  - `TearDown` (source/pcode/unit_test_setup/Example/example_test.cpp:23)
    - `void TearDown() override { testing::Mock::AllowLeak(doc_UT); }` — allows the mock to leak (preventing destruction-related failures) for the example/test environment.

- ACTION (GoogleMock custom action)
  - `ACTION(Mirror)` (source/pcode/unit_test_setup/Example/example_test.cpp:126)
    - A helper action that returns its first argument (mirrors input back), used in tests to simplify expectations that forward arguments as return values.

Local Interactions
------------------
This cluster contains multiple tests and the example fixture. The primary intra-cluster call relationships (as observed from the call graph) are:

- `TEST` → `TEST`
  - A test invoking/asserting behavior of another test (edge recorded in call graph).

- `TEST_F` (ExampleTest fixture tests) → `MOCK_METHOD`
  - The fixture configures/uses mock methods declared via `MOCK_METHOD`.

- `TEST_F` → `get_result`
  - The fixture/test calls the `get_result` forwarder on the SUT.

- `TEST_F` → `get_result_with_param`
  - The fixture/test calls the parameterized forwarder on the SUT.

- `TEST_F` → `TearDown`
  - The fixture uses the `TearDown()` override to allow mock leaks during cleanup.

- `TEST_F` → `ACTION`
  - The fixture/test uses the `Mirror` action to define custom mock behavior in expectations.

(approximate call graph)
Note: This diagram only shows the recorded intra-cluster edges. Relationships not recorded in the call graph are labeled "(inferred, unverified)".

sequenceDiagram (approximate call graph)
    participant TEST_IO as TEST (io_access_test)
    participant TEST_SB as TEST (sb_access_test)
    participant TEST_F as TEST_F (ExampleTest)
    participant MOCK as MOCK_METHOD
    participant G_get as get_result
    participant G_p as get_result_with_param
    participant TD as TearDown
    participant ACT as ACTION (Mirror)

    TEST_IO ->> TEST_SB: (edge recorded) TEST -> TEST
    TEST_F ->> MOCK: (edge recorded) TEST_F -> MOCK_METHOD
    TEST_F ->> G_get: (edge recorded) TEST_F -> get_result
    TEST_F ->> G_p: (edge recorded) TEST_F -> get_result_with_param
    TEST_F ->> TD: (edge recorded) TEST_F -> TearDown
    TEST_F ->> ACT: (edge recorded) TEST_F -> ACTION

Notes on inferred/unverified relationships:
- The SUT forwarders (`get_result`, `get_result_with_param`) are thin wrappers that call into the mocked `doc` object; that specific forwarding is implemented in the example_test but the internal calls to the mock object are only implied by the MOCK_METHOD usage (inferred, unverified by the provided call edges).
- The IO and SB tests likely call helper functions like `read_io_32b_direct`, `write`, `send_sb_msg`, etc., but these are external calls (see External Dependencies) and were not enumerated as intra-cluster edges (inferred, unverified).

External Dependencies
---------------------
This cluster both calls external helpers and is itself called by external test entry points / utilities.

Calls made by this cluster (external functions/types used by tests)
- send_sb_msg — used by SB-access tests to transmit system-bus messages.
- write — register write helper (used by IO and SB tests).
- read_io_32b_direct — direct IO access helper used by IO tests.
- check — validation/checking helpers used by tests (inferred usage).
- SB_Register32 — SB register helper/type used by SB tests.
- getInstance — factory/singleton access used by test helpers (inferred usage).
- reg — register helper accessor used by tests (inferred usage).
- wait_data_match — helper to wait for expected data to appear (used in IO tests).
- get_data — helper to fetch data from a register/queue (used by tests).

External callers into this cluster (entities that invoke symbols in this feature)
- get_result — used by external test code / harness to call the SUT forwarder (listed as an external caller in the cluster dump).
- MOCK_METHOD — external test framework (GoogleMock) interacts with the mock declarations in this cluster.
- TearDown — Google Test framework invokes the fixture TearDown override.
- ACTION — GoogleMock framework uses the custom `Mirror` action declared in this cluster.
- TEST / TEST_F — test runner / harness invokes the tests defined in this cluster (io_access_test, sb_access_test, example_test).

Usage Summary
-------------
- Use the IO and SB tests in this folder as concrete examples of verifying low-level register access and messaging behavior.
- Use the `ExampleTest` fixture and the mock declarations as a template for creating test fixtures that need to stub behavior and clean up mocks properly (note the `TearDown` AllowLeak pattern used here).
- The `ACTION(Mirror)` is a small reusable helper used when tests need a mock action that simply echoes the input back.

If you are adding or modifying tests in this module, follow the patterns shown:
- Keep SUT forwarders small and test the behavior via mock expectations.
- Use `ACTION` helpers for small custom mock behaviors.
- Ensure proper cleanup (or intentional AllowLeak) of mock objects in `TearDown()` when lifecycle constraints require it.