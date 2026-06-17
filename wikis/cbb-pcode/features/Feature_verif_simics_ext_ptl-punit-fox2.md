# Feature: verif_simics_ext_ptl-punit-fox2

## Feature Name
PUnit FOX2 Power & Mailbox Test Harness (verif/simics_ext/ptl-punit-fox2)

## Feature Description
This cluster implements a Simics-based verification harness for the PUnit (package controller / power unit) FOX2 model. It provides:

- Emulation and monitoring of PUnit fastpath, boot FSM, power-management (PkgC, CPD, CCP) flows, and sideband interfaces to GT/Media.
- Fibers that emulate asynchronous hardware threads (TSC alarms, PMSB block interfaces, CPD/Q-channel processing, PMC command handling).
- Handlers for Pmsync/PmDown messaging, register-watch-driven state machines, and HAP (hardware analysis point) signaling used by cross-cluster verification flows.
- Utilities to configure cluster prewake timing and resolved-core status tracking used by cooperative power-performance (CCP) interactions.

The cluster solves the problem of exercising and verifying complex, timing-sensitive PUnit behaviors (power state entry/exit, mailbox reads/writes, fastpath signaling, and external sideband commands) inside a Simics test environment.

## Key Classes and Functions
(Each entry lists the symbol and its source location)

- ccp_resolved_core_status_fiber (verif/simics_ext/ptl-punit-fox2/punit-fastpath.cpp:63)  
  Monitors CCP resolved core state changes per cluster. Compares CCP-resolved core masks to package thresholds and updates resolved-core status registers; triggers fastpath requests when thresholds are crossed.

- TSC_DNLD_TRIGGER_reg (verif/simics_ext/ptl-punit-fox2/punit-fox2-override.h:16)  
  Register hook that configures watchers/state machines used during package controller initialization — it gates download/trigger behavior for TSC-based operations (DFX/GFX/reset handling).

- RUN_BUSY_reg (verif/simics_ext/ptl-punit-fox2/punit-fox2-override.h:17)  
  Register watcher that drives finite-state machines for power-management features (DFX links, GFX services, resets). This entry point is also the cross-cutting flow entry to this cluster.

- cst_status_wake_handle (verif/simics_ext/ptl-punit-fox2/punit-gfx.cpp:169)  
  Interprets C-state/wake status tags from PMGT or MEDIA sources; updates core status registers and requests fastpath operations when GT/Media state changes affect package behavior.

- init (verif/simics_ext/ptl-punit-fox2/punit-haps.cpp:18)  
  Initializes and registers HAPs (hardware analysis points) and event triggers for PUnit boot, power transitions, and mailbox commands. Spawns fibers to monitor those events and drive the simulated hardware.

- gt_pmsb_block_interface_fiber (verif/simics_ext/ptl-punit-fox2/punit-gfx.cpp:51)  
  Fibers that process GT PMSB block-interface messages in a loop: parse block/telem/thermal flags and send appropriate sideband configuration commands to GT IP.

- init (verif/simics_ext/ptl-punit-fox2/punit-pq-channel.cpp:46)  
  Initializes the PunitPQchannel subsystem: spawns S1 CPD handling fibers and cluster-specific Q-run/Q-active monitors for INF, CFC Power, and CFC Clock resources across CCP parameterizations.

- pmsync_message_write (verif/simics_ext/ptl-punit-fox2/punit-pmsync-pmdown.cpp:148)  
  Processes PMC-originated write requests to PUnit registers: validates payloads, updates local model registers, and triggers boot-FSM or other side-effects depending on the message type.

- s1_cpd_fiber (verif/simics_ext/ptl-punit-fox2/punit-pq-channel.cpp:91)  
  Implements S1 CPD control: sends virtual U2C PQ signals to enabled CCPs, waits for P-ACK responses, validates CPD states, and manages fastpath register updates when CPD transitions occur.

- media_pmsb_block_interface_fiber (verif/simics_ext/ptl-punit-fox2/punit-gfx.cpp:100)  
  Monitors and handles Media PMSB Block Interface signals, mapping incoming flags to sideband commands and updating media-related state in the PUnit model.

- signal_pkgc_entry_done (verif/simics_ext/ptl-punit-fox2/punit-boot-fsm.cpp:469)  
  Completes the PkgC entry sequence: clears flow flags, updates registers, emits HAPs, and checks for early wake requests to finish the package power-state entry.

- pmc_command_fiber (verif/simics_ext/ptl-punit-fox2/punit-pmc-interface.cpp:33)  
  Polls command registers, decodes QoS parameters, and sends QoS demand messages to the PMC via the simulated system bus.

- ungraceful_flow (verif/simics_ext/ptl-punit-fox2/punit-boot-fsm.cpp:183)  
  Implements the ungraceful reset flow: deasserts PM signals, stalls/controls the Xtensa processor, toggles power domains and side signals, and triggers a simulated hardware reset sequence.

- pmsync_message (verif/simics_ext/ptl-punit-fox2/punit-pmsync-pmdown.cpp:232)  
  Top-level handler for incoming Pmsync messages: parses headers, dispatches to completion/write/read handlers, and validates packet parameters.

- setup_cluster_prewake (verif/simics_ext/ptl-punit-fox2/punit-prewake.cpp:47)  
  Calculates and configures cluster prewake timing (quantums and C6 TSC thresholds) for Ring and ICE components to enforce proper wake-up timing.

## Local Interactions
(approximate intra-cluster call graph)

The cluster contains many fibers and event-driven functions. The provided call edges show a dominant pattern where a TSC alarm generator (send_tsc_alarm) drives initialization and PM-related handlers; several fibers then process PM messages and CPD flows.

(approximate call graph)
```mermaid
sequenceDiagram
  participant send_tsc_alarm
  participant init
  participant pcode_pmdown_fiber
  participant pmsync_message_completion_without_data
  participant pmdown
  participant pmsync_message_write
  participant pmsync_message_read
  participant decode_pmsync_xtal_freq
  participant pmdown_completion_without_data
  participant pmdown_completion_with_data
  participant cfi_idle_ind_status_fiber

  send_tsc_alarm->>init: calls (many edges)
  send_tsc_alarm->>pcode_pmdown_fiber: calls
  send_tsc_alarm->>pmsync_message_completion_without_data: calls
  send_tsc_alarm->>pmdown: calls
  send_tsc_alarm->>pmsync_message_write: calls
  send_tsc_alarm->>pmsync_message_read: calls
  send_tsc_alarm->>decode_pmsync_xtal_freq: calls
  send_tsc_alarm->>pmdown_completion_without_data: calls
  send_tsc_alarm->>pmdown_completion_with_data: calls
  cfi_idle_ind_status_fiber->>init: calls
  cfi_idle_ind_status_fiber->>init: calls
```

Notes:
- The repeated edges send_tsc_alarm -> init reflect multiple TSC-driven initialization/timeout events that re-enter or wake different init-driven fibers and handlers. These are explicit in the call-edge listing.
- The graph above only asserts relationships that appear in the supplied call edges. Relationships such as "fibers causing pmsync_message to call pmsync_message_write/read" are present in the function descriptions but are not explicitly enumerated in the provided call-edge list, so they are considered inferred/unverified if mentioned elsewhere.

Inferred (unverified) interactions:
- Fastpath fibers (ccp_resolved_core_status_fiber, s1_cpd_fiber) will commonly trigger register updates that drive the boot-FSM and HAPs (e.g., signal_pkgc_entry_done) — this is described behavior but specific call edges were not provided.
- gt_pmsb_block_interface_fiber and media_pmsb_block_interface_fiber will produce sideband commands to GT/MEDIA models (via external calls such as sideband request APIs) — inferred from their descriptions.

## External Dependencies

External callers into this cluster (entry points invoked from other clusters or test harness code):
- RUN_BUSY_reg
- create_instances
- init
- d2d_qch_fiber
- add_instance
- TSC_DNLD_TRIGGER_reg
- get_atom_ccp_params
- get_big_ccp_params
- handle_disp_pm_rsp
- ccp_qchannel_fiber

External services and utilities this cluster calls (outbound dependencies):
- signal_event (HAP/event dispatcher)
- result (test result/reporting framework)
- ComputeModule (sideband/compute module interfaces)
- wait_for_signal (synchronization primitives)
- init (external initializers for other clusters)
- cold_reset_all_regs (reset helper)
- _name (naming / registry helper)
- wait_value_match_blocking (blocking wait helper)
- clear_bit (bit utilities)
- watch (register watch / override mechanism)

Cross-cutting flow:
- This cluster is visited by a higher-level cross-cutting flow starting at RUN_BUSY_reg; that flow exercises register-watch-driven power-management sequences across clusters and uses the PUnit FOX2 harness as a target.

## Operational Notes / Testing Focus
- Many behaviors are timing sensitive and driven by TSC alarms and register watches. Tests should stress the TSC download/trigger mechanisms (TSC_DNLD_TRIGGER_reg and send_tsc_alarm interactions).
- Pmsync/PmDown message handling (pmsync_message, pmsync_message_write/read) is critical for validating boot-FSM and power-down/up flows; exercise both completion-with-data and completion-without-data paths.
- CCP fastpath resolution and S1 CPD flows (ccp_resolved_core_status_fiber, s1_cpd_fiber) are central to multi-cluster power coordination — validate threshold crossing and P-ACK handling.
- GT/Media PMSB block interfaces (gt_pmsb_block_interface_fiber, media_pmsb_block_interface_fiber) should be validated for correct sideband command composition under block/telem/thermal conditions.

If you want, I can expand the call graph to include inferred call relationships between the named functions (e.g., fibers -> boot-FSM transitions) or produce a sequence of a typical PkgC entry flow through the cluster.