Feature Name
- source_pcode_flows_slow_limits_plr — Power Limit Reasons (PLR) processing for CCPs and Ring

Feature Description
- This cluster implements PLR (Power Limit Reasons) processing for the slow-limits flow (DFC/slow hardware limits) across Coherent Compute Partitions (CCPs), the ring interconnect, and the die aggregation. It:
  - Interprets hardware detailed PLR masks into meaningful reason bits (detailed, coarse-grain and fine-grain).
  - Compares shaped P-state/ratio requests against slow, fast and DFC limits and records which limit is active.
  - Maps many low-level hardware limit indicators (frequency/TRLs, RAPL power, current, thermal events, platform constraints) into PLR registers consumed by firmware/OS and PM telemetry.
  - Aggregates per-CCP and ring PLR into a die-level PLR with OS-clear masks and updates accumulated throttled time and DFC residency counters.

Key Classes and Functions
- Plr::init (source/pcode/flows/slow_limits/plr/plr.h:253)
  - Public initialization for the PLR subsystem; entry for setting up transactions and internal state.
- Plr::register_transactions (source/pcode/flows/slow_limits/plr/plr.h:256)
  - Registers firmware transactions used by PLR processing (post-reset handlers, periodic updates).
- Plr::post_reset_init (source/pcode/flows/slow_limits/plr/plr.h:258)
  - Resets/initializes PLR state after a platform reset.
- Plr::is_ccp_power_limited (source/pcode/flows/slow_limits/plr/plr.h:261)
  - Utility: reports if a CCP is currently power-limited (based on recorded PLR bits).
- Plr::get_ccp_plr (source/pcode/flows/slow_limits/plr/plr.h:264)
  - Accessor for CCP PLR state; supports clearing log bits with masks.
- resolve_ccp_plr_tx (source/pcode/flows/slow_limits/plr/plr.cpp:64)
  - Top-level CCP PLR transaction: coordinates detailed/coarse/fine grain processing when CPL3 reset phase is reached.
- process_big_ccp_detailed_plr (source/pcode/flows/slow_limits/plr/plr.cpp:88)
  - Processes detailed PLR for a big CCP: validates Acode frequency reports, checks constraints and delegates to WP and Acode limit handlers.
- process_wp4_plr (source/pcode/flows/slow_limits/plr/plr.cpp:140)
  - Evaluates WP4 (Work Point 4) performance limits: compares TRL, fast and DFC limits against frequency constraints and records specific limiting reasons.
- process_wp1_plr (source/pcode/flows/slow_limits/plr/plr.cpp:216)
  - Evaluates WP1 (Work Point 1) performance limits: compares slow limits and legacy TRL against shaped requests and records limiting reasons.
- process_ccp_coarse_grain_plr (source/pcode/flows/slow_limits/plr/plr.cpp:310)
  - Maps detailed CCP reasons into coarser categories (current, power, thermal, platform, simplification) for coarse-grain PLR.
- process_ccp_fine_grain_plr (source/pcode/flows/slow_limits/plr/plr.cpp:368)
  - Extracts specific fine-grain PLR bits for a CCP (TRL frequency limits, RAPL power, thermal events, etc.) from the detailed mask.
- process_ring_detailed_plr (source/pcode/flows/slow_limits/plr/plr.cpp:458)
  - Processes ring-detailed PLR: determines which limit (slow/fast/DFC) is active relative to requested ratio and sets reason bits accordingly.
- process_ring_coarse_grain_plr (source/pcode/flows/slow_limits/plr/plr.cpp:537)
  - Maps ring detailed reasons into coarse categories (current, power, thermal, platform, simplification) using bitmasks.
- process_ring_fine_grain_plr (source/pcode/flows/slow_limits/plr/plr.cpp:586)
  - Produces ring fine-grain PLR: maps detailed ring mask bits to fine-grain status register fields (thermal, RAPL, platform, etc.).
- resolve_die_plr_tx (source/pcode/flows/slow_limits/plr/plr.cpp:623)
  - Aggregates CCP and ring coarse-grain PLR into a die-level PLR register (PLR_DIE_LEVEL), applies OS clear masks, updates accumulated throttled time and writes TPMI register.

Local Interactions
- This cluster is driven by periodic/explicit transactions (notably update_dfc_residency_counters and resolve_* transactions). The primary observed call relationships (from the available call edges) are:
  - update_dfc_residency_counters → resolve_ccp_plr_tx
  - update_dfc_residency_counters → process_big_ccp_detailed_plr
  - update_dfc_residency_counters → process_wp4_plr
  - update_dfc_residency_counters → process_wp1_plr
  - update_dfc_residency_counters → process_acode_plr (acode handler; referenced by update flow)
  - update_dfc_residency_counters → process_ccp_coarse_grain_plr
  - update_dfc_residency_counters → process_ccp_fine_grain_plr
  - update_dfc_residency_counters → resolve_ring_plr_tx
  - update_dfc_residency_counters → process_ring_detailed_plr
  - update_dfc_residency_counters → process_ring_coarse_grain_plr
  - update_dfc_residency_counters → process_ring_fine_grain_plr
  - update_dfc_residency_counters → resolve_die_plr_tx
  - update_dfc_residency_counters → get_ccp_plr / get_ring_plr
  - update_dfc_residency_counters → calc_accumulated_throttled_time / send_hpm_leaf_perf_status_msg_tx
  - update_dfc_residency_counters → FOREACH_BITU, RASSERT, get_all_ccp_with_enabled_cores_mask, get_acode_report, sample_tsc_low (these are used by the update logic and PLR routines)

(approximate call graph)
- Mermaid sequence diagram (approximate, using observed edges):
  - Note: update_dfc_residency_counters is the main driver in the observed edges and calls into many PLR handlers.

sequenceDiagram
  participant UPD as update_dfc_residency_counters
  participant R_CCP as resolve_ccp_plr_tx
  participant B_DTL as process_big_ccp_detailed_plr
  participant WP4 as process_wp4_plr
  participant WP1 as process_wp1_plr
  participant ACP as process_acode_plr
  participant CG_CCP as process_ccp_coarse_grain_plr
  participant FG_CCP as process_ccp_fine_grain_plr
  participant R_RING as resolve_ring_plr_tx
  participant R_DTL as process_ring_detailed_plr
  participant CG_RING as process_ring_coarse_grain_plr
  participant FG_RING as process_ring_fine_grain_plr
  participant R_DIE as resolve_die_plr_tx

  UPD ->> R_CCP: call
  UPD ->> B_DTL: call
  UPD ->> WP4: call
  UPD ->> WP1: call
  UPD ->> ACP: call
  UPD ->> CG_CCP: call
  UPD ->> FG_CCP: call
  UPD ->> R_RING: call
  UPD ->> R_DTL: call
  UPD ->> CG_RING: call
  UPD ->> FG_RING: call
  UPD ->> R_DIE: call

- Inferred, unverified relationships (documented by function responsibilities):
  - process_big_ccp_detailed_plr -> process_wp4_plr (delegation)
  - process_big_ccp_detailed_plr -> process_wp1_plr (delegation)
  - process_big_ccp_detailed_plr -> process_acode_plr (delegation)
  - resolve_ccp_plr_tx -> process_big_ccp_detailed_plr / process_ccp_coarse_grain_plr / process_ccp_fine_grain_plr (coordination)

External Dependencies
- External callers into this cluster (observed):
  - get_emttm_limited_accumulator_ms
  - update_dfc_residency_counters (primary driver of PLR recomputation and DFC residency updates)
  - get_ccp_plr
  - get_ring_plr
  - init (PLR initialization from outside)
  - set_wp_wish_trls
  - clear_mask_ccp_plr
  - clear_mask_ring_plr
  - RASSERT, FOREACH_BITU (utilities used by transaction logic)

- Calls from this cluster to external services/APIs (observed):
  - get_shaped_pstate_request (read shaped request used when deciding limits)
  - sample_tsc_low (timestamp sampling for accumulated time calculations)
  - update_dfc_residency_counters (the cluster both is driven by and may itself trigger residency accounting)
  - get_cdyn_min_level (utilized when interpreting dynamic constraints)
  - write (TPMI register writes, e.g., PLR_DIE_LEVEL)
  - get_ring_dfc_limit (read ring DFC limits)
  - init (cross-init ordering)
  - read_from_ccpid (read hardware/CCP reports)
  - get_all_ccp_with_enabled_cores_mask (iteration over active CCPs)
  - TO_64 (integer helpers)

Notes and Implementation Concerns
- The PLR subsystem separates detailed, coarse-grain and fine-grain representations:
  - Detailed: bitmask directly from hardware/validators; used for per-reason diagnostics.
  - Coarse-grain: grouped reasons (power/current/thermal/platform) written to coarse PLR registers visible to OS.
  - Fine-grain: specific status bits used by telemetry and PM decision logic.
- Die-level aggregation (resolve_die_plr_tx) merges CCP and ring coarse-grain PLR, applies OS clear masks, updates throttled residency counters and writes the PLR_DIE_LEVEL TPMI register — this is a critical path for platform-visible power-limiting status.
- Several helper flows (WP1/WP4 and acode) perform nuanced comparisons between requested frequencies/ratios and multiple limit types (slow, fast, DFC, legacy TRL). These determine the precise reason bits set in detailed masks.
- Many interactions are driven from the DFC residency/update loop (update_dfc_residency_counters). Ensuring that this transaction is scheduled appropriately and that timing (TSC sampling) is accurate is important to maintain correct accumulated throttled time.

For developers: consult the listed source locations for the concrete bitmask mappings and TPMI register field definitions; the plr.cpp implementations contain the exact translation between hardware-reported reasons and the PLR registers.