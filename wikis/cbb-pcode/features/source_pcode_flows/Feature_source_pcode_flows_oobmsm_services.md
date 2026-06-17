Feature Name
- Core Telemetry Configuration (source_pcode_flows_oobmsm_services)

Feature Description
- This feature keeps per-CCP core telemetry configuration in sync with server defaults by periodically sampling a configuration source and writing the appropriate values into GPSB telemetry registers for individual CCPs. It detects when the sampled configuration changes and performs the minimum necessary register writes to align on-chip telemetry with the current policy. The mechanism is driven by periodically registered transactions and maintains small local state so that updates are only applied when needed.

Key Classes and Functions
- update_core_telemetry_config_if_needed_tx (source/pcode/flows/oobmsm_services/core_telemetry_config.cpp:10)
  - Periodic transaction handler implemented in the .cpp file.
  - Reads the sampled core telemetry configuration, compares it to locally cached values, and writes any changed settings into GPSB telemetry registers per-CCP.
  - Only writes registers for CCPs that need updating (uses per-CCP mask/state).
  - Intended to be run as a periodic transaction (transaction scheduling infrastructure used elsewhere).
- register_transactions (source/pcode/flows/oobmsm_services/core_telemetry_config.h:10)
  - Declaration in the header that registers the periodic transaction(s) used to invoke the update handler.
  - Responsible for ensuring the periodic execution of the update transaction and maintaining any registration state needed by the transaction scheduler.
- update_core_telemetry_config_if_needed_tx (source/pcode/flows/oobmsm_services/core_telemetry_config.h:18)
  - Header declaration for the update transaction (mirrors the .cpp implementation).
  - Declares state used by the update logic: a mask indicating which CCPs need updates and a last-sampled configuration value.
  - The last-sampled configuration is initialized such that the first run forces alignment with server defaults.
- init (source/pcode/flows/oobmsm_services/core_telemetry_config.h:20)
  - Initialization entry point for this feature cluster.
  - Sets up local state (mask and last-sampled config) and registers the periodic transaction(s) via register_transactions.
  - Ensures that initial conditions will cause an alignment with server defaults on first run.

Local Interactions
- The init function is responsible for preparing state and registering the periodic update transaction. It invokes:
  - init → update_core_telemetry_config_if_needed_tx (approximate call)
  - init → register_transactions (explicit)
  - init → update_core_telemetry_config_if_needed_tx (listed twice in call graph; the intent is that init both registers and may trigger an initial execution or state alignment)
- The registered periodic transaction calls update_core_telemetry_config_if_needed_tx to perform sampling, comparison, and selective register writes.

(approximate call graph)
- Mermaid sequence diagram (approximate, inferred relationships):
  - Note: only relationships present in the provided call edges are asserted.
  - Diagram:
    sequenceDiagram
      participant Init as init()
      participant Reg as register_transactions()
      participant Tx as update_core_telemetry_config_if_needed_tx()
      Init->>Reg: register periodic transaction
      Init->>Tx: initialize / perform initial alignment (inferred, unverified)
      Reg->>Tx: schedule / invoke periodically (inferred, unverified)

External Dependencies
- External callers into this cluster:
  - register_transactions — other initialization code may call this entry point to set up periodic updates.
  - init — top-level initialization code calls into this cluster to initialize state and register transactions.
- Things this cluster calls externally (runtime dependencies):
  - reset — used when clearing or reinitializing local state (inferred usage).
  - init — may call into other subsystems' init routines as part of setup (inferred).
  - write_portid_override — used to write the computed telemetry values to registers that control per-CCP telemetry port IDs.
  - get_core_gpsb_portid — used to resolve the GPSB port identifiers for a particular core/CCP before writing telemetry.
  - get_is_atom_die — used to determine special-case behavior for atom dies (affects which registers/values to write).
  - get_all_ccp_mask — used to iterate or mask over all CCPs when deciding which cores to update.
  - register_transactions — used to register this cluster’s periodic transaction with the system scheduler.
  - read — used to sample the current server or configuration value that determines telemetry settings.
  - cfsb — (configuration facility / service bus) used for reading configuration values or communicating change events.

Implementation notes and behavior
- State: a per-cluster mask and a last-sampled configuration value are maintained. The last-sampled value is initialized to a sentinel that forces the first execution to align on-chip telemetry with server defaults.
- Efficiency: only registers for CCPs that differ from the cached state are written, minimizing unnecessary GPSB traffic.
- Scheduling: the feature relies on a periodic transaction model; register_transactions ties the update transaction into the system scheduler.
- Robustness: initialization guarantees either an immediate alignment (via the init → update call) or the first scheduled run will bring hardware into sync due to the forced-mismatch initialization.

Usage summary
- Call init() as part of system startup to initialize state and register the periodic transaction.
- The periodic transaction update_core_telemetry_config_if_needed_tx will run regularly to keep per-CCP telemetry registers aligned with the authoritative configuration source, using read/cfsb to sample configuration and write_portid_override/get_core_gpsb_portid to perform register updates for applicable CCPs.