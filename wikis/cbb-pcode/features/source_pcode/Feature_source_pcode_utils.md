Feature Name
- source_pcode_utils (module::source/pcode/utils)

Feature Description
- This cluster implements low‑level utilities used across the pcode portion of the codebase. Its primary responsibilities are:
  - Compact, efficient bit-manipulation primitives and helpers (bit finding, setting/clearing, cyclic searches, byte/field extraction and insertion, population counts).
  - A lightweight event-logger API with no-op or stubbed implementations for disabled builds.
  - Higher-level helpers that use the bit primitives to perform ratio/index/voltage computations used elsewhere in power/voltage selection flows (these appear in the local call graph as get_voltage and get_index_for_ratio; their logic relies heavily on the bit helpers).

Key use cases solved:
  - Fast, portable bit operations for 8/32/64-bit words required by performance-sensitive firmware code.
  - Deterministic event logging surface for diagnostic data in constrained builds.
  - Utilities for constructing/consuming bit masks and indexed ratio structures used by voltage/ratio selection logic.

Key Classes and Functions
(Only entries with explicit file/line citations available in the code index are listed below.)

- tstb (source/pcode/utils/bit_operation.h:45)
  - Inline implementations in the bit_ops namespace for testing bits and masks.
- setb (source/pcode/utils/bit_operation.h:50)
  - Inline set/clear operations and helpers for finding/consuming set bits; cyclic operations.
- clrb (source/pcode/utils/bit_operation.h:55)
  - A broad set of low‑level bit utilities for 8/32/64-bit integers: clear, find, consume, set.
- clrmask (source/pcode/utils/bit_operation.h:60)
  - Mask-specific clear operations along with find/consume for 32/64-bit words.
- ffsb (source/pcode/utils/bit_operation.h:64)
  - First‑set‑bit and related helpers for bit scanning and small field extraction.
- fnsb (source/pcode/utils/bit_operation.h:69)
  - Next‑set‑bit helpers for linear and cyclic searches.
- cfsb (source/pcode/utils/bit_operation.h:74)
  - Consume-first-set-bit variants and field/byte manipulators.
- cnsb (source/pcode/utils/bit_operation.h:80)
  - Consume-next-set-bit utilities and population‑count related helpers.
- consume_bit (source/pcode/utils/bit_operation.h:85)
  - Dedicated consume/advance helpers used to iterate and remove set bits atomically.
- fnsb_cyclic (source/pcode/utils/bit_operation.h:87)
  - Cyclic next-set-bit search helpers (wrap-around search semantics).
- cnsb_cyclic (source/pcode/utils/bit_operation.h:93)
  - Cyclic consume-next-set-bit helpers.
- getByte (source/pcode/utils/bit_operation.h:106)
  - Byte extraction/insertion for words, byte array conversions and helpers used by higher-level bit/field operations.
- init (source/pcode/utils/eventlogger.h:26)
  - Partial EventLogger initialization and helper stubs for disabled builds.
- mark_event (source/pcode/utils/eventlogger.h:28)
  - EventLogger method overloads to mark/log events with optional payloads.
- log_event (source/pcode/utils/eventlogger.h:35)
  - EventLogger logging entry points and internal buffer management; handles different payload sizes/types.

Local Interactions
- The cluster contains both very small inline bit primitives (bit_operation.h) and small utility modules (eventlogger.h and ratio/voltage helpers). The major (documented) call relationships in the index are represented below.

(approximate call graph)
Note: this graph includes only call edges that appear in the supplied call-edge list. Edges that are not present in the index are omitted; some intra-file helper calls are likely but are labeled as inferred where noted.

sequenceDiagram
  participant get_voltage
  participant setb
  participant popcount
  participant max
  participant uint_ceil
  participant RASSERT
  participant size
  participant min
  participant generate_1_over_ratio_deltas
  participant set_bit_in_ratio_mask
  participant init_ratio_mask
  participant assure_convexity_and_mark_ratios
  participant remove_duplicate_ratio_points
  participant calculate_voltage_slopes
  participant enhance_ratio_mask_popcount
  participant get_index_for_ratio
  participant set_bit_in_ratio_mask_2
  participant init_ratio_mask_2
  participant assure_convexity_and_mark_ratios_2
  participant remove_duplicate_ratio_points_2
  participant calculate_voltage_slopes_2
  participant enhance_ratio_mask_popcount_2
  get_voltage->>setb: calls
  get_voltage->>popcount: calls
  get_voltage->>max: calls
  get_voltage->>uint_ceil: calls
  get_voltage->>RASSERT: calls
  get_voltage->>size: calls
  get_voltage->>RASSERT: calls
  get_voltage->>min: calls
  get_voltage->>max: calls
  get_voltage->>generate_1_over_ratio_deltas: calls
  get_voltage->>set_bit_in_ratio_mask: calls
  get_voltage->>init_ratio_mask: calls
  get_voltage->>assure_convexity_and_mark_ratios: calls
  get_voltage->>remove_duplicate_ratio_points: calls
  get_voltage->>calculate_voltage_slopes: calls
  get_voltage->>enhance_ratio_mask_popcount: calls
  get_voltage->>get_index_for_ratio: calls
  get_voltage->>set_bit_in_ratio_mask_2: calls
  get_voltage->>init_ratio_mask_2: calls
  get_voltage->>assure_convexity_and_mark_ratios_2: calls
  get_voltage->>remove_duplicate_ratio_points_2: calls
  get_voltage->>calculate_voltage_slopes_2: calls
  get_voltage->>enhance_ratio_mask_popcount_2: calls

sequenceDiagram
  participant get_index_for_ratio
  participant init_from_fuses
  participant add_itd
  participant RASSERT_2
  participant size_2
  participant MinMaxTemperature_t
  get_index_for_ratio->>init_from_fuses: calls
  get_index_for_ratio->>add_itd: calls
  get_index_for_ratio->>init_from_fuses: calls
  get_index_for_ratio->>add_itd: calls
  get_index_for_ratio->>RASSERT_2: calls
  get_index_for_ratio->>size_2: calls
  get_index_for_ratio->>MinMaxTemperature_t: calls

Notes on the local structure
- The bit_operation.h functions are implemented as inlined helpers in a dedicated namespace (bit_ops). They are intentionally low-level and designed for performance and predictability; many higher-level utilities (e.g., ratio/voltage helpers) depend on them for mask construction, population counts and cyclic bit scanning.
- EventLogger provides small, bounded logging primitives. In production builds the implementations are no‑ops/stubbed; in enabled builds they buffer simple event records. The EventLogger API is intentionally minimal to be safe in low-level contexts.
- get_voltage and get_index_for_ratio sit at a higher abstraction level and orchestrate many of the mask/range operations using the bit primitives. Their logic ensures convexity of ratio sets, removes duplicates, computes slopes and sets ratio masks used in voltage selection.

External Dependencies
- Incoming callers (external code that calls into this cluster):
  - weighted_avg
  - uint_round
  - write_portid_override_no_mca
  - sb_polling_wait_bit_set
  - tstb
  - PORTID
  - read_io_32b_direct
  - get_bit
  - set_data64
  - init_from_fuses
  (These are listed as "External callers into this cluster" in the index.)

- Outgoing calls (this cluster calls these external symbols):
  - weighted_avg
  - uint_round
  - TO_64
  - sb_polling_wait_bit_set
  - read_io_32b_direct
  - get_bit
  - set_data64
  - issue_mca
  - __attribute__
  - value

Operational considerations
- Bit primitives are inlined; changes to them can affect performance and code size across many call sites.
- The EventLogger API is deliberately tiny; changing its buffer or semantics requires careful consideration of build-time enablement and size constraints.
- Ratio/voltage helpers are safety/validation centric (e.g., calls to RASSERT), so their correctness is critical for system stability when they are used to pick operating points.

When to edit this page
- Add or update function citations when new helper functions are added to source/pcode/utils or when source line numbers change.
- Extend the call graph when additional intra-cluster relationships are discovered and indexed.
- Document behavior changes if EventLogger transitions from stubbed to enabled implementations or when bit primitive semantics change (e.g., definition of cyclic scanning).