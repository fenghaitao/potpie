Feature: source_pcode_drivers_ring_scalability
================================================

Feature Name
------------
Ring scalability ratio calculation and normalization

Feature Description
-------------------
This cluster implements the logic to convert measured or configured "scalability" values into an operating ratio for a ring driver and to normalize scalability readings relative to the current operating ratio. The code solves two related problems:

- Safely compute an operating ratio from raw scalability, distress factors and configured tolerance limits while avoiding divide-by-zero and out-of-range results.
- Read the current operating ratio from hardware, project an input scalability value to the same ratio space, and return a normalized (relative) scalability value.

These utilities are intended to be used by higher-level ring/pcode components that need to adapt operating parameters based on measured scalability and hardware state.

Key Classes and Functions
-------------------------
- calculate_ratio_from_scalability (source/pcode/drivers/ring/scalability/scalability.cpp:6)  
  Calculates the operating Ratio_t from a ring write-protection data structure and an upper ratio bound. Implements:
  - Projection of raw scalability into ratio space,
  - Safe division (to avoid divide-by-zero),
  - Application of tolerance and distress limits,
  - Clamping of the result into valid ratio bounds.
  Signature (from header): Ratio_t calculate_ratio_from_scalability(ring_wp_data_t& wp, Ratio_t max_ia_ratio); (source/pcode/drivers/ring/scalability/scalability.h:11)

- get_normalized_by_ratio_scalability (source/pcode/drivers/ring/scalability/scalability.cpp:28)  
  Normalizes an input scalability value p to a normalized float relative to the current operating ratio. Implementation details:
  - Reads the current operating ratio from hardware,
  - Uses calculate_ratio_from_scalability to determine target/current ratio when projecting,
  - Projects the input scalability into the same ratio units and divides to compute a normalized scalar.
  Signature (from header): float get_normalized_by_ratio_scalability(float p); (source/pcode/drivers/ring/scalability/scalability.h:13)

Local Interactions
------------------
- get_normalized_by_ratio_scalability → calculate_ratio_from_scalability  
  (declared call relationship: get_normalized_by_ratio_scalability uses calculate_ratio_from_scalability to obtain the ratio used for normalization)

- get_normalized_by_ratio_scalability → get_normalized_by_ratio_scalability  
  (declared call relationship: a self-call is present in the cluster call graph; this may indicate recursion or re-use in an overload/indirect path)

(approximate call graph)
Note: only call relationships present in the provided intra-cluster call graph are asserted below. Calls to external helpers are shown but marked "(inferred, unverified)" unless explicitly listed in the call graph.

mermaid
sequenceDiagram
    participant External as external caller
    participant Normalize as get_normalized_by_ratio_scalability
    participant Calculate as calculate_ratio_from_scalability
    participant HW as "hardware/read" (inferred, unverified)
    participant Project as "project_scalability_to_ratio" (inferred, unverified)
    participant SafeDiv as "safe_div_in_range" (inferred, unverified)
    participant Helpers as "ratio,uint_ceil,value,max" (inferred, unverified)

    External->>Normalize: call get_normalized_by_ratio_scalability(p)
    Normalize->>Calculate: call calculate_ratio_from_scalability(wp, max_ia_ratio)
    Normalize->>Normalize: (self-call) get_normalized_by_ratio_scalability(...) 
    Calculate->>Project: (inferred, unverified) project_scalability_to_ratio(...)
    Calculate->>SafeDiv: (inferred, unverified) safe_div_in_range(...)
    Calculate->>Helpers: (inferred, unverified) ratio / uint_ceil / value / max helpers
    Normalize->>HW: (inferred, unverified) read(current ratio)

External Dependencies
---------------------
This cluster relies on a small set of external helper utilities and on hardware reads:

Calls out to (used by functions in this cluster):
- project_scalability_to_ratio — projects a raw scalability measure into ratio units (inferred)
- safe_div_in_range — performs division while respecting configured ranges and guarding against divide-by-zero (inferred)
- ratio — utility/value type helpers for ratio arithmetic (inferred)
- uint_ceil — integer rounding helper (inferred)
- value / max — numeric helpers for clamping and value access (inferred)
- read — hardware access to get the current operating ratio (inferred)

Called-from (external callers into this cluster):
- get_normalized_by_ratio_scalability — intended to be called by components that need a normalized scalability measure relative to current operating ratio
- calculate_ratio_from_scalability — intended to be called by ring/pcode components that need to compute or update operating ratios from scalability/tolerance data

Notes, Constraints, and Implementation Details
----------------------------------------------
- Safety: The ratio calculation uses a safe division helper to avoid undefined behavior on zero denominators. Results are clamped to valid ratio bounds.
- Projection: Raw scalability values are projected into ratio units before being used; this keeps units consistent across calculations.
- Hardware coupling: Normalization requires reading the current operating ratio from hardware (or a hardware abstraction); callers must ensure the read operation is valid in the calling context.
- Bounds: The code enforces configured maximum internal-arrival (max_ia_ratio) and applies distress/tolerance limits from the provided wp structure, ensuring the system stays within designed operating envelopes.
- Recursion/self-call: The cluster call graph shows a self-call for get_normalized_by_ratio_scalability. Treat this as a potential recursion or internal reuse and verify in code reviews whether the intended behavior is iterative/recursive or an artifact of inlining/overloads.

Suggested places to look when maintaining this feature
------------------------------------------------------
- source/pcode/drivers/ring/scalability/scalability.cpp (lines near 6 and 28) — core implementations
- source/pcode/drivers/ring/scalability/scalability.h (lines 11 and 13) — public signatures and types
- The helper modules that provide project_scalability_to_ratio, safe_div_in_range, ratio utilities, and hardware read interfaces

This page documents the responsibilities and call relationships of the scalability/ring ratio utilities; consult the source files listed above for the concrete algorithm and any additional parameters or structure fields (e.g., wp contents) used in the calculations.