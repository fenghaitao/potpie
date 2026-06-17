Feature Name
- PUnit Simulation Throttling (verif_simics_ext_ptl-punit-fox2_fox2-punit)

Feature Description
- Purpose: Provide Simics-side throttling and stall/unstall management for the PUnit (Xtensa processing unit) in the FOX2 platform simulation. The feature monitors hardware control registers (ring/ICE C‑state FSMs, PCU fastpath, ARAT TTT valid/value registers, resource request registers, reset-phase indicators) and coordinates timed stalls (throttling) and unstalls of the PUnit to emulate power/C‑state behavior and platform throttling events accurately.
- Problem solved: Keeps simulated PUnit execution consistent with platform power-management events and throttling timers so firmware/hardware interactions that depend on timed wakeups, resource requests, or completed reset-phase tasks behave like silicon. It also reduces wasted simulation work by stalling the PUnit when no work should proceed until an external event or timer wakes it.

Key Classes and Functions
- SimicsThrottling class (declarations): init (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:10)
  - Entry point to initialize the throttling subsystem for a PUnit instance and to register fibers/handlers.
- SimicsThrottling (declarations — unstall handling): unstall_on_fastpath_update (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:11)
  - Logic used to unstall the PUnit when PCU fastpath updates show new events to process.
- SimicsThrottling (declarations — register access processing): process_reg_access (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:12)
  - Register access handling hooks used for checking fastpath and C‑state related registers.
- SimicsThrottling (declarations — enable/disable): set_enabled (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:14)
  - API to enable/disable throttling behavior and to flip internal state when simulation configuration changes.
- SimicsThrottling (declarations — memory access): process_mem_access (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:15)
  - Memory-access handling hooks used as part of detecting events that should break stalls or update throttling state.
- SimicsThrottling (declarations — reset/boot fibers): reset_phase_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:22)
  - Fiber used to coordinate reset-phase checks and to ensure required reset-phase tasks have completed before allowing processing to continue.
- SimicsThrottling (declarations — resource-request fibers): resource_request_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:26)
  - Fiber that monitors resource request registers (RING, IDI_BRIDGE) and unstalls PUnit on requests.
- SimicsThrottling (declarations — reset-phase check): check_reset_phase4_tasks_was_called (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:29)
  - Helpers to verify reset-phase 4 tasks were invoked and to manage package flow FSM transitions.
- SimicsThrottling (declarations — package FSM): check_pkgs_flow_fsm_tx_done (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:33)
  - Helpers to track completion of package flow FSM transactions for C‑state changes.
- variables_fibers_init (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:52)
  - Registers callbacks and spawns initial fibers to monitor ring/ICE C‑state FSMs, reset phase indicators, and ARAT/TTT registers.
- process_reg_access (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:87)
  - Implementation of register access processing: e.g., checks PCU_CR_FASTPATH_GLOBAL and decides if the PUnit can be stalled or must be unstalled.
- resource_request_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:122)
  - Implementation that waits on resource-request registers to assert and then takes action to unstall and reset C‑state flags.
- ring_arat_ttt_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:189)
  - Detects valid ARAT/TTT values coming via ring C‑state control registers and spawns timer fibers with captured values.
- ice_arat_ttt_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:209)
  - Monitors ICE ARAT TTT valid register writes, constructs the 64‑bit TTT value from multiple writes, and spawns arat_ttt_fiber to perform the timed unstall.
- arat_ttt_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:254)
  - The timer fiber: computes wake delay from ARAT/TTT values (using Simics time/TS C), waits the required time, then unstalls the PUnit and resets related C‑state flags.

How it works (high level)
- Initialization: init and variables_fibers_init register read/write callbacks and spawn fibers that will watch the various control registers used by the platform to indicate power transitions, resource requests, ARAT timer updates, and reset-phase progress.
- Register monitoring: process_reg_access callbacks inspect writes/reads (for example PCU_CR_FASTPATH_GLOBAL) and may stall the PUnit when no new fastpath events exist or unstall it when events arrive.
- ARAT/TTT timers: ring_arat_ttt_fiber and ice_arat_ttt_fiber detect valid 64‑bit ARAT/TTT values being composed via one or more register writes. They then create an arat_ttt_fiber that:
  - Reads current Simics time or TSC,
  - Calculates the wall-clock/wait delay until the TTT,
  - wait_time/blocking until the target,
  - when the timer expires, unstalls the PUnit and clears corresponding C‑state throttling flags.
- Resource requests & reset phases: resource_request_fiber and reset_phase_fiber watch registers indicating that parts of the system (RING, ICE, package flow FSMs, reset-phase tasks) need attention. On observed requests or completed reset-phase tasks they clear stalls and ensure package FSM state is updated.
- Stalling policy: the feature intentionally stalls the PUnit on the fastpath when there is no pending work but hardware prerequisites (e.g., reset-phase tasks or C‑state exit sequences) are not complete; it un-stalls once conditions change.

Local Interactions
- The core driver fiber is the ICE ARAT/TTT monitor; from the static call graph it calls many internal fibers and helpers:
  - ice_arat_ttt_fiber → variables_fibers_init (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:52)
  - ice_arat_ttt_fiber → init (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:10) (inferred, unverified)
  - ice_arat_ttt_fiber → unstall_on_fastpath_update (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:11)
  - ice_arat_ttt_fiber → process_reg_access (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:87)
  - ice_arat_ttt_fiber → reset_phase_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:22)
  - ice_arat_ttt_fiber → resource_request_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:122)
  - ice_arat_ttt_fiber → set_enabled (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:14)
  - ice_arat_ttt_fiber → process_mem_access (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:15)
  - ice_arat_ttt_fiber → set_on_write_fiber (inferred, unverified)
  - ice_arat_ttt_fiber → current_pkgs_state_fiber (inferred, unverified)
  - ice_arat_ttt_fiber → at_pkgc0_fiber (inferred, unverified)
  - ice_arat_ttt_fiber → ring_arat_ttt_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:189)
  - ice_arat_ttt_fiber → arat_ttt_fiber (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.cpp:254)
  - ice_arat_ttt_fiber → check_reset_phase4_tasks_was_called (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:29)
  - ice_arat_ttt_fiber → check_pkgs_flow_fsm_tx_done (verif/simics_ext/ptl-punit-fox2/fox2-punit/punit-throttling.h:33)
  - ice_arat_ttt_fiber → check_ring_cstate_fsm_tx_was_called (inferred, unverified)
  - ice_arat_ttt_fiber → check_ice_cstate_fsm_tx_was_called (inferred, unverified)

(approximate call graph)
sequenceDiagram
  participant ICE_F as ice_arat_ttt_fiber
  participant VAR_INIT as variables_fibers_init
  participant RING as ring_arat_ttt_fiber
  participant ARAT as arat_ttt_fiber
  participant RES_REQ as resource_request_fiber
  participant RESET_F as reset_phase_fiber
  participant PROC_REG as process_reg_access
  participant ENABLE as set_enabled
  ICE_F->>VAR_INIT: register callbacks / spawn fibers
  ICE_F->>RING: detect ring ARAT/TTT (spawn)
  ICE_F->>PROC_REG: examine fastpath / reg accesses
  ICE_F->>RES_REQ: monitor resource requests
  ICE_F->>RESET_F: check reset-phase tasks
  ICE_F->>ENABLE: enable/disable throttling
  RING->>ARAT: spawn arat_ttt_fiber with captured value
  ARAT->>ICE_F: (on expiry) unstalls PUnit, reset flags

External Dependencies
- External callers (entry points into this cluster):
  - init — initialization may be invoked by higher-level Simics extensions / PUnit registration code.
  - process_mem_access — called from Simics memory access hook paths.
  - set_enabled — external toggles to enable/disable throttling.
  - handle_dram_access — (external entry observed) memory/DRAM handler interactions can feed into throttling logic.
- External functions / services that this cluster uses:
  - Simics time and timer APIs: get_tsc, wait_time (used by arat_ttt_fiber to compute and sleep until TTT).
  - Simics file/handler state helpers: is_file_handler_open (platform/host interactions).
  - Simics blocking wait helpers: wait_write_blocking, wait_changed_blocking (used when waiting on register changes).
  - Simics registration and register access helpers: Register, reg, address (to hook/control CPU/registers and memory).
  - Generic Simics APIs to stall/unstall processor and to spawn fibers / callbacks (implicit).
- Notes on integration: This code is tightly coupled to Simics extension mechanisms (register hooks, fibers, timers). Proper operation depends on the PUnit/PCU register definitions and on consistent use of the platform’s reset-phase and package FSM register semantics.

Operational/Debugging notes
- Common runtime behavior to watch for:
  - ARAT/TTT handling: ensure 64‑bit values assembled from multiple register writes are atomically captured to avoid spurious short timers.
  - Fastpath register logic: stalling is only safe when the code has confirmed no pending events; incorrect fastpath checks will cause deadlocks (PUnit appears hung).
  - Reset-phase interactions: reset tasks must be detected as completed before clearing stalls; otherwise, the simulated system may proceed into invalid states.
- When extending or testing: register hooks (variables_fibers_init) are the primary place to add monitoring for new registers or to alter stalling policies.

This page captures the design and call relationships in the verif/simics_ext/ptl-punit-fox2/fox2-punit throttling code cluster to help developers reason about timer-driven unstall behavior, C‑state tracking, and reset-phase coordination in the Simics environment.