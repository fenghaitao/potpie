Feature Name
- Dynamic Frequency Control (DFC) slow-limit manager (source_pcode_flows_slow_limits_dfc)

Feature Description
- This feature implements the Dynamic Frequency Control (DFC) slow-limit flow for the pcode source path. It reads hardware fuses and runtime state to determine conservative frequency ceilings for two on-chip frequency domains (Ring and CCP). It:
  - Initializes DFC configuration (fuse enablement, offset bins, active-core thresholds).
  - Resolves and applies per-policy DFC limits based on current operating mode and active core count.
  - Applies limits to either the Ring or CCP domain and supports dynamic clipping logic when limits cross domains.
  - Tracks telemetry / residency for how long each domain has been DFC-limited.

Key Classes and Functions
- Dfc::init (source/pcode/flows/slow_limits/dfc/dfc.cpp:15)
  - Initialize the DFC subsystem: verify fuse enablement, assert compile-time constants, read and populate offset bins and active-core thresholds from hardware fuses for all supported SIMPL policies.

- Dfc::process_dfc_mode_tx (source/pcode/flows/slow_limits/dfc/dfc.cpp:167)
  - Fast event handler that processes mode transactions: reads current DFC mode from hardware control registers and updates the hardware status register to reflect the active state.

- Dfc::resolve_dfc_limit (source/pcode/flows/slow_limits/dfc/dfc.cpp:180)
  - Resolve the appropriate DFC limits for the current mode and active core count. Determines whether to limit the Ring or CCP domain and whether dynamic clipping is necessary.

- Dfc::set_dfc_limit (source/pcode/flows/slow_limits/dfc/dfc.cpp:231)
  - Compute and set the DFC limits for Ring and CCP for a given SIMPL policy. Uses simplification limits minus offset bins and consistency checks before writing limits into hardware control registers.

- Dfc::register_transactions (source/pcode/flows/slow_limits/dfc/dfc.cpp:160)
  - Register the DFC fast event handler(s) when the DFC fuse is enabled. (Declaration in header: source/pcode/flows/slow_limits/dfc/dfc.h:19)

- Dfc::resolve_dfc_limit (declaration) (source/pcode/flows/slow_limits/dfc/dfc.h:22)
  - Header declaration for resolve_dfc_limit; header also exposes is_dfc_fuse_enabled() inline accessor.

- Dfc::is_dfc_fuse_enabled (source/pcode/flows/slow_limits/dfc/dfc.h:22)
  - Inline accessor exposing whether the DFC hardware fuse is enabled.

- Dfc::is_ccp_dfc_limited (source/pcode/flows/slow_limits/dfc/dfc.h:29)
  - Inline accessor exposing whether CCP is currently DFC-limited.

- telemetry: update_dfc_residency_counters (source/pcode/flows/slow_limits/dfc/dfc_telemetry.cpp:10)
  - Update the telemetry residency counters for both CCP and Ring by checking their current limited state and calling the appropriate increment/stop helpers.

- telemetry: increment_ring_dfc_residency (source/pcode/flows/slow_limits/dfc/dfc_telemetry.cpp:24)
  - Begin/continue tracking Ring DFC residency; compute time delta and update the telemetry handler.

- telemetry: stop_ring_dfc_residency (source/pcode/flows/slow_limits/dfc/dfc_telemetry.cpp:35)
  - Stop tracking Ring DFC residency and finalize the residency delta to telemetry.

- telemetry: increment_ccp_dfc_residency (source/pcode/flows/slow_limits/dfc/dfc_telemetry.cpp:44)
  - Begin/continue tracking CCP DFC residency; compute time delta and update telemetry.

- telemetry: stop_ccp_dfc_residency (source/pcode/flows/slow_limits/dfc/dfc_telemetry.cpp:55)
  - Stop tracking CCP DFC residency, compute final delta, and update telemetry handler.

Local Interactions
- The cluster contains logic to determine, set, and track DFC limits and to report telemetry. Key intra-cluster call relationships (approximate) are:

(approximate call graph)
```mermaid
sequenceDiagram
  participant set as set_dfc_limit
  participant proc as process_dfc_mode_tx
  participant stop as stop_ccp_dfc_residency
  participant rinlim as is_ring_dfc_limited
  participant ccplim as is_ccp_dfc_limited
  participant incrR as increment_ring_dfc_residency
  participant stopR as stop_ring_dfc_residency
  participant incrC as increment_ccp_dfc_residency
  participant upd as update_dfc_residency_counters

  set ->> proc: calls (apply mode/status updates)
  stop ->> rinlim: queries
  stop ->> ccplim: queries
  stop ->> incrR: may start/continue Ring tracking
  stop ->> stopR: may stop Ring tracking
  stop ->> incrC: may start/continue CCP tracking
  stop ->> upd: update counters
  stop ->> stop: (possible self-call / recursion) (inferred, unverified)
```

- Notes on relationships:
  - set_dfc_limit invokes process_dfc_mode_tx to ensure hardware mode/status reflects newly applied limits.
  - Telemetry stop/start helpers are driven by stop_ccp_dfc_residency which decides, based on is_ring_dfc_limited/is_ccp_dfc_limited, whether to start or stop each domain's residency timers.
  - update_dfc_residency_counters orchestrates incremental updates by calling the increment/stop helpers.

External Dependencies
- This cluster calls out to several platform and utility APIs:
  - min (utility helper)
  - get_next_simpl_policy (policy iterator)
  - sample_tsc_low (time sampling)
  - calc_delta_save_last (time delta calculator / state save)
  - get_ring_simpl_limit (fetch Ring SIMPL limit)
  - get_ccp_simpl_limit (fetch CCP SIMPL limit)
  - get_curr_num_of_active_cores (runtime active core count)
  - write (hardware register write)
  - RASSERT (compile-time/runtime assertion macro)
  - update_dfc_residency_counters (exposed entry used by other clusters; also used internally)

- Incoming external callers (functions or subsystems that invoke this cluster):
  - init
  - register_transactions
  - resolve_dfc_limit
  - set_dfc_limit
  - update_dfc_residency_counters
  - get_ccp_dfc_limits
  - get_ring_dfc_limit
  - is_dfc_fuse_enabled
  - is_ccp_dfc_limited
  - is_ring_dfc_limited

Runtime / Behavioral Notes
- Initialization reads hardware fuses and populates per-SIMPL-policy tables of offset bins and active-core thresholds; if the DFC fuse is not enabled, most runtime work is skipped and fast-event registration is omitted.
- Resolution and application of limits are policy-driven and consider the number of active cores; limits are expressed as offsets subtracted from SIMPL limits, and can dynamically clip between Ring/CCP domains.
- Telemetry records how long each domain remains limited; the code tracks start timestamps and accumulates residency durations via the increment/stop helpers.

Limitations and Assumptions
- The call graph is approximate and derived from intra-cluster call edges; some self-calls or recursive behavior is marked as (inferred, unverified).
- Exact hardware register names, SIMPL policy enumeration, and bin semantics are implemented in the underlying code and hardware abstraction layers; this page summarizes behavior at the feature level.