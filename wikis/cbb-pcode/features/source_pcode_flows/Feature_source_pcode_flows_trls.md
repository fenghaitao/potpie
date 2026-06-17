Feature Name
- Turbo Ratio Limits (TRL) manager and bucket translation (source_pcode_flows_trls)

Feature Description
- This cluster implements the turbo ratio limits (TRL) management and bucket translation logic used by p-code to determine allowed CPU frequency ratios for different core-count/CLOS/CDYN conditions. It:
  - Reads TRL definitions and per-bucket ratio values from both IO registers and MSRs (including SST-PP/HP CLOS tables).
  - Converts bucketed TRL/ratio representations into MSR formats and vice‑versa.
  - Maps an active-core / p0n index into the correct bucket efficiently via a small bucket-hash cache with a linear-search fallback.
  - Tracks changes in system state (SST-PP level, HP CCPs mask, TRL registers) and updates internal TRL structures, triggering workpoint recompute flows when needed.
- The feature solves the problem of efficiently resolving per-core/clos dynamic turbo limits from hardware tables that are organized as "buckets" and "ratios", while keeping runtime lookups cheap and maintaining consistency after configuration changes or firmware updates.

Key Classes and Functions
- TrlManager (source/pcode/flows/trls/trl_manager.h:17)
  - Partial class definition for the TRL manager. Provides initialization, event registration, and public query methods to get TRL/ration limits by active cores or CLOS/CDYN conditions.
- TrlManager::post_reset_init (source/pcode/flows/trls/trl_manager.h:22)
  - Post-reset initialization hooks, event handlers, and query APIs for TRL data after a platform reset.
- TrlManager::register_transactions (source/pcode/flows/trls/trl_manager.h:25)
  - Registers periodic and firmware-update-related event handlers. Exposes APIs for querying TRL/CLOS configurations and power masks.
- TrlManager::post_fw_update_init (source/pcode/flows/trls/trl_manager.h:32)
  - Initialization routine invoked after firmware updates; ensures TRL tables are reloaded and high-priority computations are staged.
- TrlManager::handle_hpm_compute_clos (source/pcode/flows/trls/trl_manager.h:37)
  - Handles the high-priority module (HPM) compute CLOS routine and related TRL computations.
- TrlManager::get_lp_clos_cdyn_ratio_limits (source/pcode/flows/trls/trl_manager.h:43)
  - Public query: low-priority CLOS/CDYN ratio limits lookups. May trigger table loads when required.
- TrlManager::get_hp_clos_cdyn_ratio_limits (source/pcode/flows/trls/trl_manager.h:50)
  - Public query: high-priority CLOS/CDYN ratio limits lookups. Uses loaded high-priority TRL tables when SST-PP is active.
- get_p0n_bucket_data (source/pcode/flows/trls/turbo_ratio_limits.h:54)
  - Returns bucket metadata/value for the special p0n index (p0n typically denotes "per-zero noise" or p0 normalized index). Implements hashed lookup + fallback linear search and updates the internal hash for future lookups.
- get_bucket_data (source/pcode/flows/trls/turbo_ratio_limits.h:64)
  - Primary bucket lookup routine: attempts a hashed index-to-bucket translation, falls back to a linear search when hash miss or inconsistent mapping is detected, and updates the mapping cache.
- get_bucket_data_linear_search (source/pcode/flows/trls/turbo_ratio_limits.h:99)
  - Linear search helper that walks bucket definitions and returns the first bucket whose value >= requested index. Updates bucket boundary hash entries along the way to speed future lookups.
- load_buckets_from_io (source/pcode/flows/trls/turbo_ratio_limits.h:434)
  - Reads bucket boundary registers from IO. Uses static asserts to validate register layout assumptions and extracts bucket values in ascending order. Tracks the last valid bucket index for faster operations.
- load_ratios_from_msr (source/pcode/flows/trls/turbo_ratio_limits.h:573)
  - Reads and decodes turbo ratio limit values stored in a Model Specific Register (MSR), populating ratio data per bucket. Treats zero values as "no limit".
- load_hp_clos_trl (source/pcode/flows/trls/trl_manager.cpp:64)
  - Loads the high-priority CLOS TRL tables for the active SST-PP level and CDYN levels from IO registers; fills hi_prio_clos_cdyn_trl data structures.
- load_sst_pp_trl (source/pcode/flows/trls/trl_manager.cpp:148)
  - Loads SST-PP (SST-Processor Power) TRL configuration: reads bucket and ratio registers, updates MSRs and ODC registers when needed, and configures FIT info based on SST-PP level.
- update_state (source/pcode/flows/trls/trl_manager.cpp:426)
  - Monitors hardware configuration changes (HP CCPs mask, SST-PP level, TRL registers). On detected changes, triggers appropriate reloads of tables and workpoint recompute flows and ensures consistency checks on register layouts and values.

Local Interactions
- Bucket lookup and hash update flow:
  - get_bucket_data attempts an indexed hashed lookup and — on hash miss or mismatch — calls get_bucket_data_linear_search which finds the correct bucket and updates the hash map (update_bucket_hash is referenced by this flow; interactions with clip_to are used to bound values).
  - get_p0n_bucket_data is a p0n-specialized wrapper that uses the same hashed/linear search strategy to return the p0n bucket.
- Loading and conversions:
  - buckets_to_msr converts bucket and ratio representations into MSR formats and calls the following helpers: get_bucket_data, get_p0n_bucket_data, get_bucket_data_linear_search, update_bucket_hash, clip_to, to_wp4_io, from_ratios_reg, load_buckets_from_io, load_ratios_from_io, load_buckets, and load_ratios_from_msr. (These relationships are part of the internal conversion pipeline from IO representation to MSR representation.)
- State monitoring and reloads:
  - update_state drives most reload and consistency-check work: it calls sst_pp_buckets_reg_to_msr_helper, sst_pp_ratios_reg_to_msr_helper, load_sst_pp_trl, ratio_regs_check_fields, ratio_regs_compare_static_asserts, ratio_msr_reg_compare_static_asserts, ratio_regs_check_consistency, resolve_odc_trl_ratios, update_odc_trl_ratios, read_odc_turbo_max_ratio, load_legacy_trl_ratios, load_legacy_trl, get_lp_clos_cdyn_ratio_limits, get_hp_clos_cdyn_ratio_limits, handle_hpm_compute_clos, get_single_freq_ratio_limit, periodic_update_tx. These calls let update_state ensure all TRL sources are reconciled and that downstream consumers receive updated workpoints.
- Loading SST‑PP and HP CLOS:
  - load_hp_clos_trl and load_sst_pp_trl are invoked when SST-PP / HP CLOS conditions change. They populate hi_prio_clos_cdyn_trl and synchronize MSRs/ODC registers as required.

(approximate call graph)
Note: only call relationships present in the supplied intra-cluster edges are shown; nodes not in the provided list are marked "(inferred, unverified)".

sequenceDiagram
    Note over get_bucket_data, get_p0n_bucket_data: bucket lookup flow
    get_bucket_data->>get_bucket_data_linear_search: fallback linear search (inferred, per edges)
    get_p0n_bucket_data->>get_bucket_data: p0n uses general lookup
    buckets_to_msr->>get_bucket_data: uses hashed lookup (edge)
    buckets_to_msr->>get_p0n_bucket_data: p0n mapping (edge)
    buckets_to_msr->>get_bucket_data_linear_search: linear search fallback (edge)
    buckets_to_msr->>update_bucket_hash: cache maintenance (edge)
    buckets_to_msr->>clip_to: value clipping (edge)
    buckets_to_msr->>to_wp4_io: MSR/IO conversion (edge)
    buckets_to_msr->>from_ratios_reg: ratio extraction helper (edge)
    buckets_to_msr->>load_buckets_from_io: initial bucket load (edge)
    buckets_to_msr->>load_ratios_from_io: ratio load from IO (edge)
    buckets_to_msr->>load_buckets: generic bucket loader (edge)
    buckets_to_msr->>load_ratios_from_msr: fallback to MSR ratio load (edge)

    Note over update_state, load_sst_pp_trl: state update and reload flow
    update_state->>sst_pp_buckets_reg_to_msr_helper: reconcile bucket regs (edge)
    update_state->>sst_pp_ratios_reg_to_msr_helper: reconcile ratio regs (edge)
    update_state->>load_sst_pp_trl: load SST‑PP TRL (edge)
    update_state->>ratio_regs_check_fields: validate fields (edge)
    update_state->>ratio_regs_compare_static_asserts: validate layout (edge)
    update_state->>ratio_msr_reg_compare_static_asserts: validate MSR layout (edge)
    update_state->>ratio_regs_check_consistency: logical consistency checks (edge)
    update_state->>resolve_odc_trl_ratios: ODC TRL resolution (edge)
    update_state->>update_odc_trl_ratios: write ODC results (edge)
    update_state->>read_odc_turbo_max_ratio: read ODC max ratio (edge)
    update_state->>load_legacy_trl_ratios: legacy ratio load (edge)
    update_state->>load_legacy_trl: legacy TRL load (edge)
    update_state->>get_lp_clos_cdyn_ratio_limits: query LP limits (edge)
    update_state->>get_hp_clos_cdyn_ratio_limits: query HP limits (edge)
    update_state->>handle_hpm_compute_clos: trigger HPM CLOS compute (edge)
    update_state->>get_single_freq_ratio_limit: single-frequency limit lookup (edge)
    update_state->>periodic_update_tx: notify periodic tx (edge)

External Dependencies
- External callers into this cluster (entry points)
  - to_wp4_io — conversion entry for writing WP4/IO structures to registers.
  - post_fw_update_init — invoked after firmware updates to reinitialize TRL tables.
  - get_lp_clos_cdyn_ratio_limits — query entry used by other modules to get low-priority limits.
  - get_sst_pp_cdyn_p0n_bucket — external accessor for SST‑PP p0n bucket data.
  - init — TRL manager initialization (external lifecycle).
  - handle_hpm_compute_clos — externally triggered compute for HPM CLOS.
  - get_hp_ccps_mask — used to obtain high-priority CPU participation mask.
  - get_hp_clos_cdyn_ratio_limits — query entry for high-priority limits.
  - register_transactions — registers this module’s periodic and firmware-related handlers.
  - update_state — periodic or event-driven state reconciliation entry.
- What this cluster calls externally
  - operator, popcount_64 (bit/count helpers) — for mask and bit-count operations.
  - get_data64, set_data64, write (register/MSR read/write primitives) — to read hardware registers and MSRs and write updates back.
  - clip_to, value, max, ratio (utility/math helpers) — to clamp and interpret numeric fields.
  - get_sst_resolved_module_mask — to determine resolved SST masks for the platform.
  - periodic_update_tx / other notification primitives — to notify other modules after TRL changes.

Usage Patterns and Notes
- Fast runtime lookup: bucket-to-value mapping uses a small hash (cache) indexed by core-count/p0n indices; the linear search is only used on cache misses or after table reloads. The hash is updated during linear search to accelerate subsequent lookups.
- Multi-source reconciliation: TRL values can come from IO registers (preferred for runtime configuration), MSRs (fall-back or persistent store), and legacy TRL sources. update_state runs consistency checks and chooses the authoritative representation, writing reconciled values back to ODC/MSR registers when needed.
- SST-PP and HPM/HP CLOS: When SST-PP (SST-Processor Power) or high-priority CLOS is enabled the manager reads dedicated TRL tables (load_sst_pp_trl, load_hp_clos_trl) and populates hi_prio_clos_cdyn_trl structures; queries to get_hp_clos_cdyn_ratio_limits and get_lp_clos_cdyn_ratio_limits use these structures.
- Safety: load_buckets_from_io includes static assertions to ensure register layout assumptions are correct; ratio parsing routines treat zeros as "no limit" to avoid accidentally applying invalid limits.

If you need per-function implementation notes (expected inputs/outputs, data-structure layouts, or invariants such as "buckets are strictly ascending"), I can add a compact reference table for each helper function and the core data structures.