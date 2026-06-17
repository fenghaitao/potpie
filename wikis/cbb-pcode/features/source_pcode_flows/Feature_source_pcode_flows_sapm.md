Feature Name
- source_pcode_flows_sapm — SAPM (Software / Platform Energy Performance Management) per-core EPB flow

Feature Description
- This cluster implements the SAPM flow responsible for per-core Energy Performance Bias (EPB) management, runtime EPB resolution, accumulation of core cycle residency metrics, and reporting of energy/performance indicators (EPI) into the hardware performance monitor (HPM) interface. The feature:
  - reads and accumulates C0/P0 residency counters and cycle counters for each compute core (CCP),
  - computes per-core EPB dynamically using observed active vs. stalled cycles (with exponential smoothing),
  - applies configuration and thresholding logic to decide when to switch dynamic EPB modes,
  - aggregates die/socket-level EPB and EPI and reports them to HPM,
  - exposes event-driven transaction handlers registered into fast and slow loops.

Key Classes and Functions
- post_reset_init (source/pcode/flows/sapm/sapm.cpp:34)
  - Initializes SAPM state after reset: reads initial C0 residency counters for all CCPs/cores and primes accumulators and cycle counters.
- post_reset_init (source/pcode/flows/sapm/sapm.h:34)
  - Header declaration: defines the backend configuration structure used to manage EPB and hardware performance metrics (cycle counters, accumulators, config state and update methods).
- register_transactions (source/pcode/flows/sapm/sapm.cpp:17)
  - Registers SAPM transaction handlers into fast/slow loop event dispatchers (binds accumulation, config update, EPB resolve, and HPM reporting to periodic events).
- accumulate_c0p0_tx (source/pcode/flows/sapm/sapm.cpp:49)
  - Fast/periodic task that reads per-CCP C0 residency in P0 state and accumulates values used for dynamic EPB decisions.
- accumulate_c0p0_tx (source/pcode/flows/sapm/sapm.h:68)
  - Header declaration: backend member for collecting cycle data and related variables.
- update_configuration_tx (source/pcode/flows/sapm/sapm.cpp:71)
  - Updates SAPM thresholds and configuration. Calculates maximum core C0 and C0P0 residency values used to make dynamic EPB switching decisions across CCPs/cores.
- update_configuration_tx (source/pcode/flows/sapm/sapm.h:64)
  - Header declaration: declares backend methods and member variables for configuration updates, counters, and flags that control dynamic EPB.
- resolve_epb_tx (source/pcode/flows/sapm/sapm.cpp:110)
  - Computes the EPB for a specific CCP (per-core EPB resolution). Uses runtime performance metrics (non-halted vs. total cycles), applies exponential smoothing and clamps to thresholds, and may trigger per-core EPB state updates.
- resolve_epb_tx (source/pcode/flows/sapm/sapm.h:65)
  - Header declaration: method prototype and related member variables for EPB resolution.
- get_epb_value (source/pcode/flows/sapm/sapm.cpp:141)
  - Retrieves the EPB input for a CCP by following priority: BIOS configuration (if enabled) → PECI override → default (platform) EPB. Ensures proper source precedence for EPB value.
- get_input_epb (source/pcode/flows/sapm/sapm.h:70)
  - Header declaration: declares routines and state used to obtain input EPB and manage calibrated offsets, socket-level state, and disable flags.
- report_hpm_tx (source/pcode/flows/sapm/sapm.cpp:172)
  - Aggregates EPB/EPI across enabled cores, computes the minimum EPB and the Energy Performance Indicator (EPI) to be published to the HPM interface, and updates die-level EPB by considering socket state.
- report_hpm_tx (source/pcode/flows/sapm/sapm.h:66)
  - Header declaration: declares reporting methods and related member variables.
- calc_alpha (source/pcode/flows/sapm/sapm.cpp:203)
  - Extracts α (alpha) coefficient from a 32-bit MSR-formatted input (extracts mantissa/exponent per MSR spec). Alpha is used by EPB/EPI calculations and other scaling functions.
- calc_alpha (source/pcode/flows/sapm/sapm.h:71)
  - Header declaration: alpha calculation method signature and state variables used for calibration and offsets.

Key Behaviors and Notes
- EPB resolution:
  - Per-CCP EPB is computed from observed active cycles vs. total cycles (active + stalled), smoothed via an exponential filter. The resolved EPB is then bounded by configured thresholds and published as the CCP EPB value.
- Dynamic EPB switching:
  - Accumulation of C0P0 residency across cores and comparison to configured thresholds controls eligibility for switching between dynamic and static EPB modes.
- Configuration precedence:
  - get_epb_value implements a clear precedence: if BIOS EPB is enabled and present it wins; otherwise an external PECI override is considered; finally a default input is used.
- Event model:
  - register_transactions wires accumulation to fast loops and configuration/EPB/HPM updates to slow loops so the system integrates with the broader pcode transaction/event framework.
- Aggregation and reporting:
  - report_hpm_tx computes die/socket aggregates (min EPB, EPI) and writes to HPM fields; it also updates die-level state that other clusters can query.

Local Interactions
- Major internal call relationships (approximate):
  - register_transactions triggers periodic execution of:
    - accumulate_c0p0_tx
    - update_configuration_tx
    - resolve_epb_tx
    - report_hpm_tx
  - calc_alpha is used by many flows and calls into (or is used together with):
    - register_transactions (init/registration) (inferred, unverified)
    - post_reset_init
    - accumulate_c0p0_tx
    - update_configuration_tx
    - resolve_epb_tx
    - get_epb_value
    - get_input_epb
    - report_hpm_tx
    - set_socket_epb / get_socket_epb (inferred, unverified)
    - get_epb / get_die_epb (inferred, unverified)
  - get_die_epb calls:
    - accumulate_c0p0_tx
    - update_configuration_tx

(approximate call graph)
sequenceDiagram
  participant REG as register_transactions
  participant PR as post_reset_init
  participant ACC as accumulate_c0p0_tx
  participant UPD as update_configuration_tx
  participant RES as resolve_epb_tx
  participant RPT as report_hpm_tx
  participant CAL as calc_alpha
  participant GET as get_epb_value
  Note over REG: registration binds periodic handlers
  REG->>ACC: schedule/trigger accumulate_c0p0_tx
  REG->>UPD: schedule/trigger update_configuration_tx
  REG->>RES: schedule/trigger resolve_epb_tx
  REG->>RPT: schedule/trigger report_hpm_tx
  CAL->>PR: used during initialization (inferred, unverified)
  CAL->>ACC: used to process accumulated counters (inferred, unverified)
  CAL->>UPD: used for configuration calculations (inferred, unverified)
  CAL->>RES: used when resolving EPB (inferred, unverified)
  RES->>GET: queries input EPB precedence

External Dependencies
- External functions and services this cluster calls:
  - read_from_ccpid (reads per-CCP counters)
  - read_from_lpid (reads per-lcore/per-package counters as applicable)
  - get_all_ccp_with_enabled_cores_mask (finds CCPs with active cores)
  - get_coremask_by_ccp_id (map CCP to its core mask)
  - REGISTER_FAST_EVENT_HANDLER / REGISTER_SLOW_EVENT_HANDLER (register periodic handlers)
  - max, get_field (utility helpers used in calculations)
  - calc_delta_save_last (helper for counter deltas and state save)
  - update_configuration_tx (note: can also be invoked externally—configuration update API)
- External callers / entry points into this cluster:
  - resolve_epb_tx
  - get_pcu_misc_config_epb_peci_override_enable (configuration read)
  - get_epb_value
  - get_die_epb
  - report_hpm_tx
  - update_configuration_tx
  - get_socket_epb
  - accumulate_c0p0_tx
  - get_epb
  - register_transactions

When to inspect this code
- When tuning/adding dynamic EPB behavior (thresholds, smoothing constants, residency logic).
- When debugging per-core EPB divergence from BIOS or PECI values.
- When integrating new counters or modifying how EPI is calculated and reported to HPM.
- When adjusting event registration (fast vs slow loop periodicity) or when porting SAPM into a different transaction/event framework.

Summary
- The source_pcode_flows_sapm cluster implements the runtime loop that collects core residency metrics, resolves per-core EPB using a smoothed metric, enforces configuration and overrides, and reports aggregated EPB/EPI to the HPM. It is event-driven, configurable, and provides clear precedence among BIOS/PECI/default EPB sources.