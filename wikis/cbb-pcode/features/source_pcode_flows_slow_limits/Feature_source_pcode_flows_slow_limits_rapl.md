# Feature: source_pcode_flows_slow_limits_rapl

## Feature Name
RAPL / RACL slow-limit flow (module::source/pcode/flows/slow_limits/rapl)

## Feature Description
This feature implements the "slow" power/thermal limit flows for RAPL (Running Average Power Limit) and RACL (Ring/Cache Admission Control Limits) in P-code. It:

- Restores, maintains and enforces per-CLOS and per-CCP RAPL/RACL limits that are persisted across firmware updates and resets.
- Samples Uncore/CCF/CBO counters to compute interconnect bandwidth utilization and uses that to dynamically adjust ring (RACL/RAPL) limits.
- Updates hardware UFS (Uncore Frequency Scaling) ADV CONTROL parameters used for dynamic limit computation.
- Resolves architecture-level throttling decisions (asserting PROCHOT, disabling droop throttle output) when computed limits fall below configured minimum ratios.
- Publishes computed CLOS configuration and CCP counts through HPM messages.

The goal is to ensure platformwide slow-path power/thermal control using CLOS/CCP mappings, CCF bandwidth sampling, and RAPL/RACL enforcement while restoring state across resets and firmware updates.

## Key Classes and Functions
(Cited with source path and start line)

- init (source/pcode/flows/slow_limits/rapl/rapl.cpp:32)  
  Loads RAPL parameters (slopes and bases) from hardware fuses for different SST power-performance levels, configures minimum IA ratio, and validates static constants.

- post_reset_init (source/pcode/flows/slow_limits/rapl/rapl.cpp:66)  
  Initializes hardware counters and default limits after reset. Enables CBO lookup counters, takes initial samples for bandwidth calculations, and sets default CLOS limits (no limit).

- post_fw_update_init (source/pcode/flows/slow_limits/rapl/rapl.cpp:106)  
  Restores RAPL performance limits and reasons saved in an HPM message after a firmware update by parsing and re-applying those values.

- parse_hpm_rapl_perf_limit (source/pcode/flows/slow_limits/rapl/rapl.cpp:125)  
  Parses an HPM message that encodes saved RAPL performance limits. Restores per-CLOS limits, computes maximums, and updates limit-reason and RACL limits.

- register_transactions (source/pcode/flows/slow_limits/rapl/rapl.cpp:114)  
  Registers slow-event handlers (transactions) for RAPL/RACL flows: limit resolution, bandwidth sampling, configuration messaging, etc.

- resolve_excursion_to_min (source/pcode/flows/slow_limits/rapl/rapl.cpp:193)  
  Compares current CLOS limits to minimum allowed values and updates the "excursion to minimum" status and SST CP status register for CLOS groups.

- resolve_arch_throttle (source/pcode/flows/slow_limits/rapl/rapl.cpp:224)  
  Checks if RAPL or RACL limits fall below the configured minimum ratio and, if so, asserts fast PROCHOT and disables droop-throttle output; otherwise restores defaults.

- resolve_ccp_rapl_and_racl_tx (source/pcode/flows/slow_limits/rapl/rapl.cpp:272)  
  Resolves and applies RAPL and RACL limits for a given CCP index: determines CCP's CLOS group, updates counters used for reporting, and enforces limits (subject to feature-disable flags).

- compute_ccf_bw_utilization_tx (source/pcode/flows/slow_limits/rapl/rapl.cpp:298)  
  Samples CBO lookup counters across the CBOs, computes deltas over the sample interval, aggregates them into a CCF bandwidth measure, and updates an exponentially-weighted moving average utilization.

- resolve_ring_rapl_tx (source/pcode/flows/slow_limits/rapl/rapl.cpp:350)  
  Resolves ring (RAPL/RACL) limits by considering UFS throttle mode, computed CCF bandwidth utilization and UFS ADV CONTROL parameters. Uses fixed-point arithmetic to compute a dynamic limit and applies it.

- send_hpm_comp_clos_cfg_msg_tx (source/pcode/flows/slow_limits/rapl/rapl.cpp:430)  
  Sends a COMPUTE_CLOS_CONFIG HPM message with CCP counts per CLOS group and resets the counters for the next reporting interval.

- update_ufs_adv_ctrl_reg (source/pcode/flows/slow_limits/rapl/rapl.cpp:450)  
  Reads/writes UFS ADV CONTROL registers to set slope/base parameters (two lines) based on current performance-profile (PP) level; also triggers subflows that reconcile limits after the change.

- Header declarations (source/pcode/flows/slow_limits/rapl/rapl.h)  
  - post_reset_init() override (rapl.h:51)  
  - resolve_ring_rapl_tx(unsigned int) (rapl.h:69)  
  - register_transactions() override (rapl.h:54)

## Local Interactions
The cluster contains interaction patterns for initialisation, sampling, limit computation, and messaging. The most central function is update_ufs_adv_ctrl_reg which triggers many reconciling flows; resolve_excursion_to_min is another hub used during state restoration and reconciliation.

(approximate call graph)

Mermaid sequence diagram (approximate call graph):

sequenceDiagram
    participant update as update_ufs_adv_ctrl_reg
    participant parse as parse_hpm_rapl_perf_limit
    participant exc as resolve_excursion_to_min
    participant arch as resolve_arch_throttle
    participant ccp as resolve_ccp_rapl_and_racl_tx
    participant ccf as compute_ccf_bw_utilization_tx
    participant ring as resolve_ring_rapl_tx
    participant send as send_hpm_comp_clos_cfg_msg_tx

    update->>parse: calls
    update->>exc: calls
    update->>arch: calls
    update->>ccp: calls
    update->>ccf: calls
    update->>ring: calls
    update->>send: calls
    exc->>init: (inferred, unverified) calls/init flows
    exc->>post_reset_init: (inferred, unverified) calls
    exc->>post_fw_update_init: (inferred, unverified) calls
    exc->>register_transactions: (inferred, unverified) calls
    exc->>parse: calls
    exc->>arch: calls
    exc->>ccp: calls
    exc->>ccf: calls
    exc->>ring: calls
    ccf->>compute_ccf_bw_utilization_tx: self (sampling loop)

Notes on local behavior:
- update_ufs_adv_ctrl_reg repeatedly appears as a reconciler that, after updating UFS ADV CONTROL fields, invokes the limit parsing, excursion checks, throttle resolution, per-CCP resolution and bandwidth computation flows to bring runtime state in line with new parameters.
- resolve_excursion_to_min is invoked during initialization and restoration (init, post_reset_init, post_fw_update_init, register_transactions) and then drives multiple limit-resolving flows to ensure SST/CP state is consistent with minimum limits.
- compute_ccf_bw_utilization_tx is the dedicated sampling transaction that computes the CCF bandwidth utilization metric used by resolve_ring_rapl_tx.
- resolve_ccp_rapl_and_racl_tx and resolve_ring_rapl_tx are per-CCP and per-ring enforcement paths that apply limits computed from stored parameters and real-time utilization metrics.
- send_hpm_comp_clos_cfg_msg_tx periodically sends a COMPUTE_CLOS_CONFIG message with CCP counts gathered by resolve_ccp_rapl_and_racl_tx.

(Only call relationships listed in the provided intra-cluster edges are asserted above; where the call graph indicated mutual/recursive invocations or interactions with init/post_reset/post_fw flows those are labeled "inferred, unverified".)

## External Dependencies
Calls this cluster makes (external symbols / services):
- sample_tsc_low — timestamp sampling for interval/delta calculations.
- reset — used to reset counters or state (inferred from reset interactions).
- uint_round — integer rounding helper used in fixed-point arithmetic.
- write — low-level register write primitive.
- init — external init helper (used in some reconcilation paths).
- get_all_ccp_with_enabled_cores_mask — used to get CCP <-> core enablement masks for reporting/enforcement.
- write_portid_override — used for register access with portid override.
- REGISTER_SLOW_EVENT_HANDLER — registration macro used by register_transactions.
- is_in_c0 — CPU power-state query helper.
- get_cbo_logical_mask — used to enumerate/iterate CBO counters for CCF sampling.

External callers into this cluster (entry points exposed to other modules or flows):
- init (entry to initialize RAPL parameters)
- post_reset_init (called after system reset to enable counters and defaults)
- post_fw_update_init (called after firmware update to restore persisted limits)
- register_transactions (to hook slow-event handlers into the P-code slow-event dispatcher)
- parse_hpm_rapl_perf_limit (HPM message parsing entry used by external HPM handling to restore state)

External hardware / platform dependencies:
- UFS ADV CONTROL registers and related platform fuse fields (slopes/bases for RAPL calculation)
- CBO lookup counters (hardware counters sampled to compute CCF bandwidth utilization)
- HPM messaging transport for COMPUTE_CLOS_CONFIG and saved RAPL perf limits
- SST (Speed Select Technology) CP status register and PROCHOT/droop-throttle outputs for architecture-throttle enforcement

## Notes and Implementation Highlights
- Bandwidth utilization is aggregated from distributed CBO lookup counters and smoothed with an EWMA to avoid noisy reactions.
- Ring/RAPL dynamic limits are calculated using fixed-point arithmetic from UFS ADV CONTROL slope/base parameters and the measured utilization.
- The feature maintains per-CLOS limits, reasons and CCP-counts; these are preserved via HPM messages so state can be recovered after firmware updates.
- Safety checks ensure that if limits fall below a configured minimum ratio, architecture-level throttles are asserted to protect the platform.

If you need sequence diagrams focused on a specific flow (e.g., per-CCP limit resolution or the bandwidth sampling loop), I can generate a narrower interaction diagram.