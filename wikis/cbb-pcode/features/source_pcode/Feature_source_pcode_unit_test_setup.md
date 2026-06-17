Feature Name
- source_pcode_unit_test_setup (PCode unit-test helper utilities)

Feature Description
- This feature cluster provides a small collection of low-level helpers used by the p-code unit-test setup. It supplies:
  - bit- and byte-level utilities for scanning, testing, setting, clearing and multiplexing bits/bytes;
  - a population-count implementation;
  - a deterministic/random utility used for unit-test data generation; and
  - a singleton "FakeTie" accessor used by the byte-multiplexer test harness.
- The main goal is to centralize fast, test-focused implementations of common bit/byte operations needed when constructing and validating p-code test vectors, rather than depending on heavier runtime components.

Key Classes and Functions
- getInstance (source/pcode/unit_test_setup/pm_tie.h:49)
  - Returns a static FakeTie singleton instance: static FakeTie & getInstance() { static FakeTie instance; return instance; }
- TSTB (source/pcode/unit_test_setup/pm_tie.h:54)
  - Tests a single bit in a 32-bit integer: bool TSTB(uint32_t num, int bit) const { return ((num >> bit) & 0x1); }
- SETB (source/pcode/unit_test_setup/pm_tie.h:56)
  - Sets a bit in a 32-bit integer in-place: void SETB(uint32_t & num, int bit) const { num |= (1ull << bit); }
- FNSB (source/pcode/unit_test_setup/pm_tie.h:61)
  - Finds the Next Set Bit in a 32-bit mask starting from an index; returns the bit index or -1 if none found.
- FNSB64 (source/pcode/unit_test_setup/pm_tie.h:75)
  - Finds the Next Set Bit across a 64-bit range represented as high/low 32-bit masks; returns absolute bit position or -1.
- CNSB (source/pcode/unit_test_setup/pm_tie.h:87)
  - Finds the next set bit in a 32-bit mask, writes result back and clears that bit in the mask.
- CNSB64 (source/pcode/unit_test_setup/pm_tie.h:92)
  - Finds the next set bit across a 64-bit pair (high/low), writes the result and clears the corresponding bit in the appropriate mask.
- POPCNT (source/pcode/unit_test_setup/pm_tie.h:104)
  - Counts the number of set bits in a 32-bit unsigned integer using bitwise arithmetic.
- get_byte (source/pcode/unit_test_setup/pm_tie.h:113)
  - Returns a single byte from a 32-bit word at byte_index: (num >> (byte_index*8)) & 0xFF.
- BYTE_MUXES (source/pcode/unit_test_setup/pm_tie.h:115)
  - The principal, higher-level routine in this cluster: performs byte-wise multiplexing between two 32-bit inputs. Selection is done per-byte via a selection vector; selection options include taking the byte from input A, input B, or computing the MAX/MIN of corresponding bytes. Internally uses the bit/byte helpers and the FakeTie singleton to coordinate test-case behavior.
- e (source/pcode/unit_test_setup/meta_utils.h:44)
  - A default_random_engine constructed from a random device seed: std::default_random_engine e(r());
- dis (source/pcode/unit_test_setup/meta_utils.h:69)
  - Helper that constructs a uniform_int_distribution with provided bounds: std::uniform_int_distribution<unsigned long long> dis(low, high);

Local Interactions
- The primary control flow within the cluster centers on BYTE_MUXES, which orchestrates byte-level selection and relies on many of the smaller helpers:
  - BYTE_MUXES → getInstance (retrieve FakeTie singleton)
  - BYTE_MUXES → TSTB / SETB (bit test/set helpers)
  - BYTE_MUXES → FNSB / FNSB64 / CNSB / CNSB64 (next-set-bit and clear-next-set-bit helpers)
  - BYTE_MUXES → POPCNT (population count used as part of selection logic)
  - BYTE_MUXES → get_byte (extract individual bytes for compare/select)
- A separate, small dependency: dis → e (distribution constructed using the engine)
- (approximate call graph)
  - Note: this diagram reflects the observed analysis edges between functions in this cluster.

  Mermaid sequence diagram (approximate call graph):
  ```mermaid
  sequenceDiagram
    BYTE_MUXES->>getInstance: get singleton
    BYTE_MUXES->>TSTB: test bit
    BYTE_MUXES->>SETB: set bit
    BYTE_MUXES->>FNSB: find next set bit (32)
    BYTE_MUXES->>FNSB64: find next set bit (64)
    BYTE_MUXES->>CNSB: find+clear (32)
    BYTE_MUXES->>CNSB64: find+clear (64)
    BYTE_MUXES->>POPCNT: popcount
    BYTE_MUXES->>get_byte: extract byte
    dis->>e: use random engine
  ```

External Dependencies
- Calls into this cluster (entry points / external callers)
  - Analysis indicates the following entry points are used externally to access functionality in this cluster: e, TSTB, POPCNT, getInstance, SETB. These represent the functions that other clusters or runtime test harnesses can call.
- What this cluster uses externally
  - Standard library random facilities:
    - std::default_random_engine (meta_utils.h:e)
    - std::uniform_int_distribution (meta_utils.h:dis)
  - Common string/utility operations referenced by static analysis (for printing/logging or test output): c_str, result, str, template (these appear as external references in the cross-cluster analysis).
  - Note: some identifiers (e.g., POPCNT, getInstance) appear in both lists due to being used as both callable entry points and internal helpers depending on call context in the analysis data.
- Cross-cutting flows
  - This cluster is visited by two cross-cutting flows labeled "main" (the main test harness or runner interacts with the utilities to build and validate p-code test data).

Notes and Usage Guidance
- BYTE_MUXES is the main consumer of the bit/byte primitives and should be the primary focus when writing or debugging p-code byte-selection tests.
- The bit-scanning helpers (FNSB, FNSB64, CNSB, CNSB64) implement low-level scanning/consumption of set-bit masks; they are optimized for test scenarios where iterating set bits and clearing them is required.
- POPCNT is implemented in-place (software bit tricks) rather than relying on hardware intrinsics to keep tests portable across toolchains used in the test environment.
- The FakeTie singleton returned by getInstance centralizes any per-run state required by the multiplexing tests; prefer using getInstance() rather than constructing FakeTie directly in tests.