# Feature: source_pcode_unit_test_setup_utils

## Feature Name
Unit-test utilities for pcode IO / register mocking (source/pcode/unit_test_setup/utils)

## Feature Description
This feature provides a small framework of utilities used by unit tests that simulate pcode-sideband and IO register behavior. It implements:
- Lightweight 32-/64-bit register wrappers with methods for reading/writing raw data, manipulating individual bits and bitfields, and comparing register state.
- Mocked sideband (SB) key construction and register access helpers used to assemble messages and validate bus transactions.
- Trace and IO access helpers to record or inject register operations and to emulate hardware polling behavior (waiting for bit/data matches).

These utilities solve the problem of exercising pcode logic without real hardware by providing deterministic, test-friendly primitives that emulate register reads/writes, bit-level operations, and sideband messaging semantics.

## Key Classes and Functions
(Each entry lists the symbol and its source location)

- get_data (source/pcode/unit_test_setup/utils/register.h:21)  
  Read raw 32-bit register data and support templated compile-time field access patterns.

- set_data (source/pcode/unit_test_setup/utils/register.h:22)  
  Write raw 32-bit register data and provide templated and runtime APIs to modify register contents.

- get_field (source/pcode/unit_test_setup/utils/register.h:44)  
  Runtime APIs to extract a field or single bit from a 32-bit register and perform comparisons.

- set_field (source/pcode/unit_test_setup/utils/register.h:48)  
  Low-level bitfield setter for 32-bit registers; supports masking and value placement into fields.

- get_bit (source/pcode/unit_test_setup/utils/register.h:52)  
  Helpers to sample a single bit or masked bits from the register value.

- set_bit (source/pcode/unit_test_setup/utils/register.h:56)  
  Set or assign an individual bit (or mask) on the register value.

- clear_bit (source/pcode/unit_test_setup/utils/register.h:60)  
  Clear specific bits or masks on the register value.

- consume_bit (source/pcode/unit_test_setup/utils/io_reg_access.h:568)  
  Mock register operation used to "consume" or wait for a bit transition; used in polling/wait helpers.

- clear_mask (source/pcode/unit_test_setup/utils/register.h:64)  
  Clear a mask region on the register and optionally assign boolean values into bit positions.

- assign_bit (source/pcode/unit_test_setup/utils/register.h:68)  
  Assign a single bit to 0/1 and provide equality-comparison semantics based on register data.

- write_message (source/pcode/unit_test_setup/utils/trace.h:81)  
  Overloaded wrappers to write trace/log messages with varying arity to a mock trace object used by tests.

- create_key (source/pcode/unit_test_setup/utils/sb_reg_access.h:159)  
  Build a sideband key (header/payload/extended address pair). Handles extended addressing by applying masks and offsets.

- write (source/pcode/unit_test_setup/utils/io_reg_access.h:78)  
  Write a value into the internal map of mocked registers for a given header; updates existing entries or creates new ones.

- IO_Register32 (source/pcode/unit_test_setup/utils/io_reg_access.h:488)  
  Constructor/initializer for a 32-bit IO register wrapper. Also contains helpers to write special-purpose registers (e.g., XTAL).

- IO_Register64 (source/pcode/unit_test_setup/utils/io_reg_access.h:525)  
  Constructor/initializer for a 64-bit IO register wrapper with associated run/busy bit references and a synchronized write helper.

Notes:
- Several register utilities provide both compile-time templated overloads and runtime parameterized variants so tests can use either static field definitions or dynamic offsets/masks.
- Equality operators are implemented to compare register contents by stored data rather than by pointer identity.

## Local Interactions
The cluster is organized around register and IO-access helpers. The primary orchestrator in the intra-cluster call graph is send_pmsb_msg_posted, which drives many lower-level helpers when constructing and issuing sideband messages in tests.

(approximate call graph)
- send_pmsb_msg_posted → update (inferred, unverified)
- send_pmsb_msg_posted → read
- send_pmsb_msg_posted → write
- send_pmsb_msg_posted → getInstance (inferred, unverified)
- send_pmsb_msg_posted → set_mca (inferred, unverified)
- send_pmsb_msg_posted → set_data
- send_pmsb_msg_posted → get_field
- send_pmsb_msg_posted → set_field
- send_pmsb_msg_posted → data_high (inferred, unverified)
- send_pmsb_msg_posted → get_data64 (inferred, unverified)
- send_pmsb_msg_posted → set_data64 (inferred, unverified)
- send_pmsb_msg_posted → cr_header (inferred, unverified)
- send_pmsb_msg_posted → cr_payload (inferred, unverified)
- send_pmsb_msg_posted → cr_ext_addr (inferred, unverified)
- send_pmsb_msg_posted → cr_ext_dest (inferred, unverified)
- send_pmsb_msg_posted → is_extended (inferred, unverified)
- send_pmsb_msg_posted → read (duplicate edge in graph)
- send_pmsb_msg_posted → sb_polling_wait_data_match
- send_pmsb_msg_posted → sb_polling_wait_bit_match
- send_pmsb_msg_posted → sb_polling_wait_bit_set
- send_pmsb_msg_posted → sb_polling_wait_bit_clear
- send_pmsb_msg_posted → read_portid_override (inferred, unverified)
- send_pmsb_msg_posted → write (duplicate edge)
- send_pmsb_msg_posted → write_portid_override (inferred, unverified)
- send_pmsb_msg_posted → wait_for_sb_completion (inferred, unverified)
- send_pmsb_msg_posted → create_key
- send_pmsb_msg_posted → read_no_mca (inferred, unverified)
- send_pmsb_msg_posted → send_sb_msg
- send_pmsb_msg_posted → send_sb_msg_posted

Mermaid (approximate call graph):
(note: label indicates this is approximate and some edges are inferred)
sequenceDiagram
    participant Poster as send_pmsb_msg_posted
    participant SetData as set_data
    participant GetField as get_field
    participant SetField as set_field
    participant Write as write
    participant CreateKey as create_key
    participant SB_Poll as sb_polling_wait_bit_set
    Poster->>SetData: set_data(...)
    Poster->>GetField: get_field(...)
    Poster->>SetField: set_field(...)
    Poster->>CreateKey: create_key(...)
    Poster->>Write: write(...)
    Poster->>SB_Poll: sb_polling_wait_bit_set(...)
    Poster->>SB_Poll: sb_polling_wait_data_match(...)
    Note right of Poster: many other read/write and helper edges (inferred)

## External Dependencies
- External callers (who call into this cluster):
  - TO_64
  - sb_polling_wait_bit_set
  - read_io_32b_direct
  - get_bit
  - set_data64
  - send_pmsb_msg_posted
  - sb_polling_wait_data_match
  - set_dirty_bit
  - sb_polling_wait_bit_match
  - clear_mask

- External services / functions this cluster calls:
  - sb_polling_wait_bit_set (used by higher-level flows)
  - tstb (testbench/trace helpers, inferred)
  - read_io_32b_direct (hardware read shim)
  - get_bit (bit helpers may call into or be called by external helpers)
  - set_data64 (64-bit data helpers)
  - __attribute__ (compiler attributes used in implementations)
  - clrmask / value (mask utilities, inferred)
  - send_pmsb_msg_posted (cluster is both caller and callee in some test flows)
  - sb_polling_wait_data_match

Notes on integration:
- These utilities are intended for unit-test contexts and depend on test harness pieces such as the mock trace and the in-memory register map. They are not hardware drivers — they emulate or stub hardware behaviors for deterministic tests.
- The cluster exposes both low-level primitives (set/get/clear bits, create_key) and higher-level helpers (IO_Register32/64 constructors, write_message) so test code can compose from either level.

If you need examples of using these helpers in a test (common patterns for asserting bit polling or composing posted sideband messages), I can add short usage snippets.