Feature: source_pcode_utils_test
===============================

Feature Name
------------
source_pcode_utils_test — Unit and utility tests for pcode utils

Feature Description
-------------------
This cluster contains the unit tests and small test helpers for the utility components in the pcode codebase (Fixed point conversion, bit operations, hysteresis behavior, run-length encoding, physical unit literals, V/F curve interpolation, ITD logic, hash table behavior, and related math utilities). The test code verifies correctness of numeric conversions, iteration macros, compression/decompression invariants, and small algorithmic building blocks used by production code. Helpers in this cluster (for example, compression validation and monotonicity checks) are used repeatedly by multiple test cases to exercise algorithms under a variety of inputs.

Key Classes and Functions
-------------------------
Below are the primary test functions and helpers in this cluster. Each entry lists the function name and its source file + start line for quick lookup.

- hlp_monotonic (source/pcode/utils/test/hysteresis_test.cpp:17)  
  Helper function to exercise a hysteresis object for monotonic behavior by stepping inputs, applying hysteresis update logic, and computing the threshold where the object's output changes.

- TEST (source/pcode/utils/test/vf_curve_test.cpp:18)  
  A test case (VFCurve DOA check) that initializes a V/F curve with configured fuse values (voltage/frequency ratios) and asserts that interpolation yields expected values.

- TEST (source/pcode/utils/test/fixed_point_test.cpp:11)  
  Unit tests for FixedPointConverter; verifies conversion from floating-point to fixed-point and back for signed/unsigned types with multiple bit widths and sign configurations.

- TEST (source/pcode/utils/test/bit_operation_test.cpp:9)  
  Unit test validating the FOREACH_BITU macro behavior across several mask scenarios: empty masks, single-bit masks, and multi-bit masks. Ensures correct iteration and index extraction.

- FOREACH_BITU (source/pcode/utils/test/bit_operation_test.cpp:13)  
  Test cases specifically focused on exercising the FOREACH_BITU macro to validate iteration semantics and edge cases.

- TEST (source/pcode/utils/test/itd_test.cpp:23)  
  ITD DOA unit test that validates voltage correction calculations driven by configured fuse parameters and temperature ranges.

- TEST (source/pcode/utils/test/math_utils_test.cpp:14)  
  Unit test for int_floor (integer floor conversion); checks behavior for positive, zero, and negative floats using both static and randomized inputs.

- compress_and_check (source/pcode/utils/test/run_length_encoding_test.cpp:13)  
  Helper template that compresses a provided buffer using a specified RLE implementation, validates the compressed size, then decompresses and verifies the decompressed output matches the original.

- TEST (source/pcode/utils/test/run_length_encoding_test.cpp:32)  
  RLE test case for empty input: verifies RLE output is correctly formatted (header indicating zero length) and decompresses to the empty buffer.

- TEST (source/pcode/utils/test/hysteresis_test.cpp:78)  
  Hysteresis unit test for unsigned integer types: steps the input up and down and asserts the computed threshold and final value match expectations.

- TEST (source/pcode/utils/test/physical_units_test.cpp:12)  
  Tests for physical unit literal helpers and metric prefixes (milli, micro, nano, mega, giga) across time, voltage, frequency, and resistance units.

- TEST_F (source/pcode/utils/test/hash_table_test.cpp:16)  
  Fixture-based test validating get_and_allocate_key_index behavior: finding free slots and handling full-table conditions.

- SetUp (source/pcode/utils/test/hash_table_test.cpp:9)  
  HashTableTest fixture setup method: initializes key table with unused sentinel values and configures test assertions for full-table cases.

- frand (source/pcode/utils/test/run_length_encoding_test.cpp:71)  
  Small helper returning a double random in [0,1): used to generate randomized test data for RLE and probabilistic tests.

Local Interactions
------------------
The cluster is primarily composed of test cases that call shared helpers and common fixture setup/teardown routines. Tests frequently call fixture SetUp / TearDown and a small number of helpers (hlp_monotonic, compress_and_check, frand) to avoid duplicating test logic.

(approximate call graph)
```mermaid
sequenceDiagram
  participant TEST as TEST (various files)
  participant SetUp as SetUp (hash_table_test.cpp:9)
  participant TearDown as TearDown (external)
  participant hlp as hlp_monotonic (hysteresis_test.cpp:17)
  participant compress as compress_and_check (run_length_encoding_test.cpp:13)
  participant frand as frand (run_length_encoding_test.cpp:71)

  TEST->>SetUp: call (fixture setup)
  TEST->>hlp: call (monotonicity helper) (inferred, unverified)
  TEST->>compress: call (compress_and_check)
  TEST->>frand: call (random inputs)
  TEST->>TearDown: call (fixture teardown)
```

Notes on inferred/unverified edges:
- Many TEST→TEST edges listed in the cluster summary indicate that some tests reuse helpers or other tests but the exact internal test-to-test calls are not explicit; those relationships are marked as inferred where not explicitly listed above.

External Dependencies
---------------------
This test cluster relies on several production interfaces and global helpers from other clusters/tasks. It also exposes a small set of entry points used by the test harness.

- External functions/values this cluster calls:
  - override_fuse (external production/test helper)
  - get_num_points (curve utilities)
  - to_fixed_point_round (fixed-point conversion helper)
  - result (generic result/assert helper)
  - get_worst_temps / maxT (temperature utilities used by ITD tests)
  - now (time helper used by some tests)
  - fast_exp (math helper)
  - ratio (V/F ratio helper)

- Entry points (external callers into this cluster / test harness interactions):
  - FOREACH_BITU (test macro validated by tests)
  - TEST, TEST_F (GoogleTest cases in this cluster are picked up by the test runner)
  - SetUp, TearDown (fixture lifecycle functions used by the test runner)

Practical Notes
---------------
- The helpers hlp_monotonic and compress_and_check are central to reusing test logic: they encapsulate common looped validation (hysteresis stepping and RLE round-trip checks respectively).
- The tests validate both deterministic behavior (literal inputs, sentinel values) and stochastic behavior (frand-based randomized inputs).
- Because these files are test-only, the cluster is focused on correctness checks and defensive assertions rather than runtime performance.

If you need a per-file test coverage summary or links to the precise test assertions inside each TEST case, I can generate a short map showing which production function or invariant each test exercises.