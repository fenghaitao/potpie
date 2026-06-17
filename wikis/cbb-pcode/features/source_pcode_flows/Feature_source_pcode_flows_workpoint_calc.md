Feature Name
- Workpoint Calculation and PL4 Budgeting (module::source/pcode/flows/workpoint_calc)

Feature Description
- This cluster computes and commits voltage/frequency workpoints (WPs) and per-domain power allocations for the platform power-management firmware (pcode). It determines safe operating points for IA, GT, SA, Ring and ICE domains by calculating dynamic and leakage currents, deriving power from voltage/frequency points, validating constraints (PL4 budget, SVID limits, etc.), and performing corrective allocation (including panic borrowing and low-frequency forcing) when budgets are tight. It also exposes debugging print helpers and binary-search helpers used when exploring WP spaces.

Key Classes and Functions
- find_workpoint (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:72)
  - Top-level allocator that finds optimal WPs for SA, GT and IA domains, updates global PL4 budgets and issues final workpoints.
- calc_workpoint_tx (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:32)
  - Entry point to calculate and commit IA workpoint; resolves DFC limits, computes CCP/Ring workpoints and triggers GVFSM actions.
- calc_and_allocate_gt_wp (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:211)
  - Computes GT electrical parameters, validates constraints and (if needed) does a binary search or forces low-frequency mode to meet power constraints.
- calc_and_allocate_ia_wp (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:266)
  - Computes and allocates IA workpoint by evaluating Ring/ICE electricals, validating constraints and performing binary-search-based reductions when limits are exceeded.
- ia_binary_search (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:514)
  - Binary-search step specialized for IA workpoints: copies natively computed WPs, evaluates electricals and constraint satisfaction/throttling.
- binary_search (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:551)
  - Generic binary-search helper used to narrow WP index ranges using a callback evaluator.
- all_domain_constraints_met (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:360)
  - Validator that checks whether a domain’s computed WP meets PL4, SVID voltage/current and other constraint sets; updates reasons for failure.
- update_global_power_budget (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:322)
  - Updates PL4 global budget accounting for a domain’s intended power usage; detects and adjusts shared pool/allocations when violations occur.
- do_panic_allocation (source/pcode/flows/workpoint_calc/workpoint_calc.cpp:738)
  - Panic-mode reallocation for SA domain: computes deficit and borrows power from GT/IA by forcing LFM (Low Frequency Mode) as necessary to cover deficits.
- init_from_fuses_shared (source/pcode/flows/workpoint_calc/power_calculator.h:9)
  - Initializes leakage model parameters from hardware fuses; used to compute leakage currents as a function of V/T.
- update (source/pcode/flows/workpoint_calc/workpoint_calc_data.h:15)
  - Data structure methods to track per-domain budgets (allocated, used, borrowed) and compute effective/safe power values.
- print_sa_wp, print_gt_wp, print_ring_wp, print_ice_wp (source/pcode/flows/workpoint_calc/dummy_structs_and_functions.h:27,63,73,92)
  - Static debugging utilities to log detailed WP parameters for SA, GT, Ring, ICE and PL4 budget statistics (voltage, power, allocation, etc.). Used for diagnostics and trace output.

Local Interactions
- High-level allocation flow:
  - calc_workpoint_tx and find_workpoint drive domain WP computation and committing.
  - For each domain, the calculator computes electricals (dynamic/leakage currents → power), calls all_domain_constraints_met, and then update_global_power_budget to decide whether the WP is feasible.
  - calc_and_allocate_gt_wp and calc_and_allocate_ia_wp perform domain-specific evaluation; when limits are exceeded they use binary_search / ia_binary_search to find the highest feasible WP.
  - If PL4 budget shortfalls occur for critical domains (e.g., SA), do_panic_allocation is invoked to borrow power from other domains and force LFM where necessary.
  - init_from_fuses_shared is used by power calculation helpers to initialize leakage models; update holds budget accounting state.

- (approximate call graph)
  - calculate_corrected_cdyn_factor -> init_from_fuses_shared
  - calculate_corrected_cdyn_factor -> calculate_dynamic_current
  - calculate_corrected_cdyn_factor -> calculate_leakage_current
  - calculate_corrected_cdyn_factor -> calculate_power
  - calculate_power -> init_from_fuses_shared
  - calculate_power -> calculate_corrected_cdyn_factor
  - calculate_power -> calculate_dynamic_current
  - calculate_power -> calculate_leakage_current
  - calculate_power -> calculate_power (recursive/iterative pattern in evaluation)
  - actions_post_gvfsm_trigger -> post_reset_init
  - actions_post_gvfsm_trigger -> calc_workpoint_tx
  - actions_post_gvfsm_trigger -> compute_ccp_wps (inferred, unverified)
  - actions_post_gvfsm_trigger -> compute_ring_wp (inferred, unverified)
  - actions_post_gvfsm_trigger -> commit_ucie_wp (inferred, unverified)
  - actions_post_gvfsm_trigger -> commit_ccps_wp (inferred, unverified)
  - actions_post_gvfsm_trigger -> commit_ring_wp (inferred, unverified)
  - actions_post_gvfsm_trigger -> send_wp_traces (inferred, unverified)
  - actions_post_gvfsm_trigger -> signal_change_ia
  - actions_post_gvfsm_trigger -> force_recalc_all_domains (inferred, unverified)
  - actions_post_gvfsm_trigger -> wp_calc_launcher_tx (inferred, unverified)
  - actions_post_gvfsm_trigger -> pre_fw_update_halt
  - actions_post_gvfsm_trigger -> set_safe_workpoint_for_fw_update_exit
  - Note: The diagram and above edges are approximate and reflect the provided intra-cluster call edges. Edges labeled “(inferred, unverified)” are present in the cluster interaction list but were not enumerated as exact call sites in the provided fragment.

External Dependencies
- External callers into this cluster (calls that invoke workpoint calc functions):
  - calculate_leakage_current
  - set_safe_workpoint_for_fw_update_exit
  - pre_fw_update_halt
  - signal_change_ia
  - calculate_dynamic_current
  - register_transactions
  - update (data updater from outside)
  - calc_workpoint_tx (entry from higher-level flow)
  - post_reset_init
  - calculate_power

- External calls made by this cluster (what it relies on / triggers):
  - pre_fw_update_halt (invoked during certain GVFSM flows)
  - REGISTER_FAST_EVENT_HANDLER (registers event handlers)
  - calculate_dynamic_and_throttled_current (detailed current calc)
  - init_from_fuses (platform fuse init path)
  - compute_ccp_workpoints (external WP computation helpers)
  - voltage (voltage conversion/utilities)
  - compute_workpoint (external WP computation helper)
  - trigger (GVFSM trigger mechanism)
  - issue_workpoint (final issuance of WP to hardware)
  - calculate_power (shared power calculation utilities; also a caller into cluster)

Notes and operational considerations
- The cluster centralizes sensitive budget accounting for PL4 — incorrect accounting or missed constraint checks can cause unsafe WP issuance; all_domain_constraints_met and update_global_power_budget are therefore critical for platform safety.
- Binary search helpers (binary_search, ia_binary_search) are used to reduce frequency/voltage gracefully when limits are exceeded, avoiding abrupt full throttling where possible.
- Debug print helpers are present in the same compilation unit as dummy structs; they are intended for logging and diagnostics and should be no-ops or stripped in production builds where trace density or code size is a concern.