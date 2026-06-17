Repository Overview
===================

This repository implements platform control firmware (PCODE) and associated verification/simulation infrastructure used to manage power, performance and hardware bring-up for a complex SoC. It contains the PCODE runtime (drivers, control flows, kernel primitives, reset and mailbox interfaces), telemetry and crashlog handling, workpoint and power-management logic, plus a large set of verification simulators and test scaffolding (fox2 simulation, Simics extensions, DVFS FSMs, PUnit models, SVID/VR models, etc.).

System Purpose
--------------
- Provide PCODE (platform microcontroller) functionality: drivers for on-chip subsystems, power/performance flows, reset and bring-up sequences, crashlogging and mailbox command handling.
  - Example: hardware LUT/ring configuration routines live in the drivers module (source/pcode/drivers/lut_pcode.cpp:15).
- Implement SoC telemetry, periodic statistics aggregation, and shaping/limit logic for P-states, DVFS and related flows.
  - Example: periodic telemetry/statistics update is implemented in source/pcode/flows/periodic_statistic_update.cpp:34.
- Support unit testing, fuzz/coverage harnesses, and verification models (fox2 simulation, Simics extensions) that emulate cores, PUnits, VRs and compute modules for functional verification.
  - Example: 4-state integer (Xint) support in the simulator infra (verif/foxcode/fox2/source/fox2sim/infra/xint.h:33).
- Provide simulation models for cores, DVFS FSMs, and SVID/VR behavior used by verification environments.
  - Example: core execution fiber and power-model logic (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:337).

Major Subsystems
----------------
- PCODE Core (runtime and flows)
  - drivers: Low-level HW register drivers and configuration code for domains (LUT, ring, SA, etc.). (source/pcode/drivers/lut_pcode.cpp:15)
  - flows: Higher-level power/thermal/telemetry flows, P-state shaping, workpoint calculation, and periodic tasks. (source/pcode/flows/periodic_statistic_update.cpp:34)
  - kernel: Fastpath/event descriptor and kernel primitives used by PCODE tasks. (source/pcode/kernel/fastpath_event_desc.h:20)
  - mailbox: Mailbox command dispatch and handler implementations for PCODE↔host commands. (source/pcode/mailbox/mailbox.h:53)
  - reset: Multi-phase reset and bring-up orchestration for the SoC. (source/pcode/reset/reset.cpp:246)
  - crashlog: Crash log agent and data-collection routines. (source/pcode/crashlog/crashlog_agent.cpp:1001)
  - utils: Generic helpers (bit ops, containers, debug printing, etc.). (source/pcode/utils/bit_operation.h:45)

- Hardware Subsystem Drivers
  - ring/CCF drivers: Ring and interconnect LUT and ring control code. (source/pcode/drivers/ring/pcode_lut_config_c.cpp:15)
  - SA / memory subsystem: Memory subsystem configuration, QCLK/workpoint management. (source/pcode/drivers/sa/memory_subsystem.cpp:152)
  - CCP / BigCore configuration: Big core CCP and CCP manager configuration flows. (source/pcode/drivers/ccp_manager.cpp:369)

- Power/Workpoint & DVFS Management
  - workpoint calculation and commit logic (SA/GT/Ring/ICE). (source/pcode/flows/workpoint_calc/dummy_structs_and_functions.h:27)
  - DVFS state machines and shaping logic (pstate shaping, HPM/RAPL limits). (source/pcode/flows/pstates.cpp:114)

- Verification & Simulation (fox2 / Simics)
  - fox2 simulation infra and expression evaluation: detailed models of cores, threads, and arithmetic/logical semantics. (verif/foxcode/fox2/source/fox2sim/infra/xint.h:33)
  - core and compute-module models: Core fiber, power models, mailbox command emulation. (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:337; verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module.cpp:462)
  - PUnit models and DVFS FSMs: PUnit memory handler and DVFS FSM implementations for verification. (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:50; verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:107)
  - SVID/VR simulation: Voltage stepper, dispatcher and VR access fibers. (verif/foxcode/fox2/source/fox2sim/svid/svid_vr.cpp:82)

- Test, Coverage & Unit Test Setup
  - Unit-test harnesses and example flows to exercise PCODE functionality, fuzz/coverage scaffolding, and integration with HPM. (source/pcode/unit_test_setup/flows, source/pcode/fuzz_coverage)

Dependency Layout
-----------------
High-level dependency flow (edges indicate "depends on / imports"):
- source/pcode (top-level PCODE package)
  - depends on: drivers, drivers/ring, drivers/sa, flows, flows/cbb_cstates, flows/dfx_flows, flows/fw_update, flows/oobmsm_services, flows/palpha, utils
  - Example: source/pcode → source/pcode/drivers (root module relationships)
- Drivers feed into flows and kernel primitives
  - flows orchestrate domain drivers, shape requests and call workpoint commit code from drivers/sa and drivers/ring.
- Kernel and mailbox are core shared services
  - Many subsystems (flows, drivers, unit tests) call into kernel fastpath/event primitives (source/pcode/kernel/fastpath_event_desc.h:20) and mailbox command handling (source/pcode/mailbox/mailbox.h:53).
- Reset & Crashlog are invoked during bring-up and error handling
  - Reset package coordinates with drivers and kernel during Phase 2 bring-up (source/pcode/reset/reset.cpp:246).
  - Crashlog agent reads registers and transactor interfaces for diagnostic capture (source/pcode/crashlog/crashlog_agent.cpp:1001).
- Verification and simulation layers depend on PCODE interfaces and metadata
  - verif/simics_ext and fox2 models import or mirror PCODE behaviors and common metadata to emulate hardware for unit tests and regression runs (verif/foxcode/fox2/source/common_metadata/metadata.cpp:637).
- Test/setup modules and punit-utils act as bridges
  - punit-utils (Simics extension) integrates PUnit simulation with PCODE HPM, kernel, mailbox and utils: verif/simics_ext/ptl-punit-fox2/punit-utils → source/pcode/hpm, source/pcode/kernel, source/pcode/mailbox, etc.

Root modules (examples of top-level entry points)
- source/pcode (main PCODE sources) → drivers, flows, kernel, ... (see above).
- source/pcode/examples, workarounds, unit_test_setup/* and verif/simics_ext/* act as entry points for tests and verification and depend on the core PCODE packages.

Module Responsibilities (selected major modules)
-----------------------------------------------
Each entry lists the module responsibility and one source location that demonstrates or implements that responsibility.

- source/pcode/drivers
  - Responsibility: Low-level hardware configuration and register wrangling for multiple on-chip domains (LUTs, rings, CCF, CCPs). Many functions compile hardware masks and program CRs for slices and cores.
  - Example: LUT calculation function and CORE LUT configurator (source/pcode/drivers/lut_pcode.cpp:15, source/pcode/drivers/lut_pcode.cpp:1195).

- source/pcode/flows
  - Responsibility: Implements runtime flows: telemetry aggregation, P-state shaping, policy enforcement, DFX flows, and workpoint calculation orchestration. Orchestrates requests across CCPs and domains.
  - Example: periodic statistics aggregation (source/pcode/flows/periodic_statistic_update.cpp:34); P-state shaping (source/pcode/flows/pstates.cpp:114).

- verif/foxcode/fox2/source/fox2sim/infra
  - Responsibility: Simulation infrastructure including 4-valued integer arithmetic (Xint), expression evaluation, and primitives used by higher-level sim models.
  - Example: Xint implementation and bitwise/validity handling (verif/foxcode/fox2/source/fox2sim/infra/xint.h:33).

- verif/foxcode/fox2/source/fox2sim
  - Responsibility: Core simulation models and expression library used by verification harnesses (random expressions, popcount, type conversions).
  - Example: expression classes and operations (verif/foxcode/fox2/source/fox2sim/expressions.h:540).

- source/pcode/utils
  - Responsibility: Utility helpers—bit operations, masks, find/consume semantics, and other low-level helpers used across PCODE.
  - Example: bit operation helpers and inline utilities (source/pcode/utils/bit_operation.h:45).

- verif/foxcode/fox2/source/fox2sim/punit
  - Responsibility: PUnit memory handler and transaction simulation for verification; breakpoint and transaction tracking logic.
  - Example: PUnit memory access handling interface (verif/foxcode/fox2/source/fox2sim/punit/punit_memory_handler.h:50).

- verif/simics_ext/ptl-punit-fox2/punit-gvfsm
  - Responsibility: Base DVFS FSM class and derived DVFS state machines for modeling phase management, register updates and transitions for PUnit power/frequency control.
  - Example: DVFS FSM base class and spawn helper (verif/simics_ext/ptl-punit-fox2/punit-gvfsm/punit-dvfs-fsms.h:107).

- verif/simics_ext/ptl-punit-fox2
  - Responsibility: Simics extension glue code to integrate punit models, fastpath handlers, and register watchers for PCODE verification.
  - Example: fastpath/resolved-core-status fiber for CCP state monitoring (verif/simics_ext/ptl-punit-fox2/punit-fastpath.cpp:63).

- source/pcode/mailbox
  - Responsibility: Mailbox command dispatch, command handler functor, and command implementations (PECI/host-facing commands, crashdump retrieval).
  - Example: Mailbox class and CommandHandler initialization (source/pcode/mailbox/mailbox.h:53); crashdump command handler (source/pcode/mailbox/peci_mbx.cpp:607).

- source/pcode/reset
  - Responsibility: Multi-phase system reset and hardware bring-up logic; writes device configuration CRs during reset phases and orchestrates IP resets and clock distribution.
  - Example: Phase 2 reset orchestration (source/pcode/reset/reset.cpp:246); PnP perf CR updates for CCF slices (source/pcode/reset/ccf_pnp_perf_crs_updates.cpp:4).

- verif/foxcode/fox2/source/common_metadata
  - Responsibility: Parse and expose device register metadata used by verification and simulation environments, including register field processing and alias setup.
  - Example: MSGC register registration and field processing (verif/foxcode/fox2/source/common_metadata/metadata.cpp:637; metadata.cpp:352).

- source/pcode/drivers/ring
  - Responsibility: Ring/CCF-specific LUT and ring control configuration, broadcasting to response tables and ring control register setup across slices.
  - Example: ring LUT calculation and core LUT control (source/pcode/drivers/ring/pcode_lut_config_c.cpp:15; source/pcode/drivers/ring/pcode_lut_config_c.cpp:2142).

- source/pcode/drivers/sa
  - Responsibility: Memory subsystem (SA) configuration, storing and applying trained QCLK points, and committing memory workpoints to hardware.
  - Example: Reading trained QCLK points (source/pcode/drivers/sa/memory_subsystem.cpp:152); workpoint commit (source/pcode/drivers/sa/memory_subsystem.cpp:464).

- source/pcode/kernel
  - Responsibility: Kernel-level fastpath/event descriptors and helper macros used to implement performant PCODE event handling and second-level fastpaths.
  - Example: FastPathEventDesc constructors and mappings (source/pcode/kernel/fastpath_event_desc.h:20).

- source/pcode/crashlog
  - Responsibility: Crash log agent and collection logic for diagnostic capture, recipe-driven data collection, and crash trigger handling.
  - Example: crashlog instruction execution loop (source/pcode/crashlog/crashlog_agent.cpp:1001); main trigger (source/pcode/crashlog/crashlog.cpp:242).

- source/pcode/flows/cbb_cstates
  - Responsibility: C-state entry/exit FSMs and core stopping logic for CFC and related power domains; coordinates timers and abort handling across cores/clusters.
  - Example: core stop state machine run loop (source/pcode/flows/cbb_cstates/cbb_cstate_handle_cores.cpp:16); FSM transaction loop (source/pcode/flows/cbb_cstates/cbb_cstate_fsm.cpp:80).

- verif/foxcode/fox2/source/fox2sim/cores
  - Responsibility: Core execution fiber, power modeling, CPD flow handling and thread lifecycle simulation for verification.
  - Example: core fiber main loop and power-model recalculation (verif/foxcode/fox2/source/fox2sim/cores/core.cpp:337; core.cpp:138).

- verif/foxcode/fox2/source/fox2sim/compute_modules
  - Responsibility: Compute module simulation: mailbox command emulation, HWP request aggregation, and electrical request generation.
  - Example: PCODE→UCODE mailbox command execution and CCP HWP request fiber (verif/foxcode/fox2/source/fox2sim/compute_modules/compute_module_ia.cpp:199; compute_module.cpp:462).

- source/pcode/flows/workpoint_calc
  - Responsibility: Workpoint calculation helpers and debug printing utilities for SA/GT/Ring/ICE domains in the workpoint decision path.
  - Example: debug print helpers for SA workpoints (source/pcode/flows/workpoint_calc/dummy_structs_and_functions.h:27).

- verif/foxcode/fox2/source/fox2sim/svid
  - Responsibility: SVID/VR simulation: voltage stepping behavior, CR access fiber, and dispatcher that emulate regulator behavior in verification.
  - Example: VR stepper and SVID CR access fiber implementations (verif/foxcode/fox2/source/fox2sim/svid/svid_vr.cpp:82; svid_block.cpp:324).

How to Use This Overview
------------------------
- Use the Major Subsystems section to locate the code responsible for a given domain (e.g., memory workpoints in drivers/sa, telemetry and shaping in flows, crash capture in crashlog).
- Follow the Dependency Layout to understand which modules are safe to modify without cascading changes (utilities and kernel primitives are widely used).
- Use the per-module file citations to jump to representative implementation points when exploring the codebase.

If you need a focused walkthrough (e.g., how P-state shaping flows into workpoint commits, or how crashlog recipes are executed), tell me which subsystem and I will produce a follow-up mapping of call flows and key functions.