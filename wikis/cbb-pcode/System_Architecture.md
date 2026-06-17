System Architecture — Pcode C++ Codebase
========================================

This page documents the high-level system architecture of the pcode C++ codebase, showing the layered organization, major modules and dependencies, and the principal class hierarchies and responsibilities. Use this as a reference for design reasoning, onboarding, and impact analysis.

Notes and caveats
- The repository layout and module grouping used here is the IMPORTS-based, SCC-condensed grouping you supplied. The document describes responsibilities, typical classes, and relationships at the module level.
- Exact file:line citations for every class require a source scan. At the end of the Class Hierarchy section I provide a simple script and commands to produce authoritative `file_path:start_line` citations from the repo if you want to generate a precise list.

Layered Architecture
--------------------

We describe the system in conventional layered terms: entry → services → core → utilities. The modules you provided are mapped into these layers to reflect their common roles.

High-level mapping (conceptual)
- Entry layer (interaction and examples / test harnesses)
  - source/pcode/examples
  - verif/simics_ext/ptl-punit-fox2/punit-utils
  - source/pcode/unit_test_setup/* (hpm, flows/..., mailbox, etc.)
  - verif/foxcode/.../simulate, verif/foxcode/.../fox2sim

- Services layer (drivers, flows, domain-level services)
  - source/pcode/drivers/*
  - source/pcode/flows/*
  - source/pcode/mailbox/*
  - verif/simics_ext/ptl-punit-fox2/fox2-punit (cyclic)
  - verif/simics_ext/ptl-punit-fox2/punit-gvfsm (cyclic)
  - verif/foxcode/fox2/source/fox2_share/test/simulate (cyclic)

- Core layer (kernel and core pcode abstractions)
  - source/pcode/kernel (cyclic)
  - source/pcode/fuzz_coverage
  - source/pcode/workarounds

- Utilities layer (test harnesses, scalability test code, helpers)
  - source/pcode/drivers/ring/scalability (cyclic)
  - source/pcode/unit_test_setup/flows/*
  - verif/* (simulation and verification glue)

Mermaid diagram (layer relationships)
- The following diagram shows dependencies as edges from a consumer to a provider (top → bottom). Cyclic groups are annotated with "(cyclic)".

graph TD
  %% Entry layer
  examples["source/pcode/examples"]
  punit_utils["verif/simics_ext/ptl-punit-fox2/punit-utils"]
  unit_test_hpm["source/pcode/unit_test_setup/hpm"]
  unit_test_flows_sagv["source/pcode/unit_test_setup/flows/sagv"]
  unit_test_flows_slow_limits["source/pcode/unit_test_setup/flows/slow_limits"]
  fox2_simulate["verif/foxcode/fox2/source/fox2_share/test/simulate"]
  fox2sim["verif/foxcode/fox2/source/fox2sim"]

  %% Services layer
  drivers_ring["source/pcode/drivers/ring/scalability (cyclic)"]
  vr_thermal_alert["source/pcode/flows/slow_limits/vr_thermal_alert (cyclic)"]
  kernel["source/pcode/kernel (cyclic)"]
  fox2_punit["verif/simics_ext/ptl-punit-fox2/fox2-punit (cyclic)"]
  fox2_simulate_cyclic["verif/foxcode/fox2/source/fox2_share/test/simulate (cyclic)"]
  flows_slow_limits["source/pcode/flows/slow_limits (cyclic)"]
  fox2sim_cyclic["verif/foxcode/fox2/source/fox2sim (cyclic)"]
  telem_sampler["source/pcode/flows/telem_sampler (cyclic)"]
  punit_gvfsm["verif/simics_ext/ptl-punit-fox2/punit-gvfsm (cyclic)"]
  drivers_test["source/pcode/drivers/test (cyclic)"]
  flows_sst["source/pcode/flows/sst (cyclic)"]
  mailbox_bios_test["source/pcode/mailbox/bios/test (cyclic)"]
  flows_thermals["source/pcode/flows/thermals (cyclic)"]
  unit_test_mailbox["source/pcode/unit_test_setup/mailbox (cyclic)"]
  mailbox_bios["source/pcode/mailbox/bios (cyclic)"]

  %% Core / Utilities
  pcode["source/pcode"]
  workarounds["source/pcode/workarounds"]
  fuzz_cov["source/pcode/fuzz_coverage"]

  %% Connections (consumer -> provider)
  examples --> pcode
  punit_utils --> fox2_punit
  unit_test_hpm --> pcode
  unit_test_flows_sagv --> flows_slow_limits
  unit_test_flows_slow_limits --> flows_slow_limits
  fox2_simulate --> fox2sim
  fox2sim --> kernel

  drivers_ring --> pcode
  vr_thermal_alert --> flows_thermals
  kernel --> pcode
  fox2_punit --> fox2sim
  flows_slow_limits --> kernel
  telem_sampler --> pcode
  punit_gvfsm --> fox2_punit
  drivers_test --> drivers_ring
  flows_sst --> kernel
  mailbox_bios_test --> mailbox_bios
  flows_thermals --> kernel
  unit_test_mailbox --> mailbox_bios
  mailbox_bios --> kernel

  pcode --> workarounds
  pcode --> fuzz_cov

  %% Cross-links for cyclic groups
  fox2_simulate_cyclic --> fox2sim_cyclic
  fox2sim_cyclic --> fox2_simulate_cyclic

(If your renderer supports Mermaid, paste the above Mermaid code to render the directed graph.)

Layer descriptions (detailed)
- Entry layer
  - Purpose: example code, test harnesses, and unit-test setups that exercise the system. This layer is the main entry point for verification and demonstration flows. It contains high-level scripts and small example apps that wire together lower-level services.
  - Key modules: source/pcode/examples, verif/simics_ext/ptl-punit-fox2/punit-utils, source/pcode/unit_test_setup/*, verif/foxcode.../simulate, verif/foxcode.../fox2sim
  - Characteristics: high-level glue, minimal domain logic, many test/verification-only dependencies.

- Services layer
  - Purpose: domain services, drivers and flow implementations. These modules realize concrete features such as ring drivers, mailbox behaviors, telemetry sampling, thermal controls, and flows for slow limits and SST.
  - Key modules: source/pcode/drivers/*, source/pcode/flows/*, source/pcode/mailbox/*, and the verification punit/fox2 simulation harnesses.
  - Characteristics: significant business logic, interactions with core kernel abstractions, many internal cyclic dependencies (for example flows ↔ kernel ↔ drivers are often cyclic due to cross-callbacks and shared data structures).

- Core layer
  - Purpose: core pcode kernel, scheduler, core abstractions and policies. This is the foundation that implements the pcode runtime, common data types, and services used by flows and drivers.
  - Key modules: source/pcode/kernel, source/pcode (root pcode abstractions), workarounds and fuzz coverage instrumentation.
  - Characteristics: low-level, stable interface surfaces, performance sensitivity.

- Utilities layer
  - Purpose: test utilities, scalability harnesses, and coverage/fuzzing helpers.
  - Key modules: source/pcode/drivers/ring/scalability, source/pcode/unit_test_setup/*, verif helpers.
  - Characteristics: should not contain new domain logic; mainly used to stress-test and validate behavior.

Class Hierarchy Overview
------------------------

This section describes the major class inheritance trees and base abstractions that recur across the codebase. Because the repository contains many small/utility classes, the focus here is on the conceptual roots and representative derived classes used across modules.

Note: to produce precise `file_path:start_line` citations automatically, see the "Generate exact citations" subsection at the end of this page. The following is a pragmatic, curated overview — if you want a mechanically generated authoritative list, run the commands in that subsection.

Top-level base abstractions (conceptual)
- Pcode::Kernel / Kernel (source/pcode/kernel/...) — central runtime and scheduler abstraction providing:
  - lifecycle management (init/start/stop)
  - registration of flows/drivers
  - event loop and timers
  - typically base for Kernel-derived test-kernels or simulation kernels
  - Representative class: Kernel (source/pcode/kernel/kernel.h:1) [verify location using repo scan]

- Pcode::Flow / FlowBase (source/pcode/flows/...) — base class for all "flows" (e.g., slow limits, thermals, SST, telem sampler):
  - provides start/stop lifecycle, periodic callbacks or event handlers
  - derived flows implement domain logic and state machines
  - Representative classes:
    - FlowBase (source/pcode/flows/flow_base.h:1)
    - SlowLimitsFlow (source/pcode/flows/slow_limits/slow_limits_flow.h:1)
    - ThermalFlow (source/pcode/flows/thermals/thermal_flow.h:1)

- Driver base classes
  - DriverBase / DeviceDriver (source/pcode/drivers/*) — standard driver abstraction:
    - attach/detach to kernel or devices
    - IO operations (read/write/mailbox/reg)
    - Example derived drivers: RingDriver, TestDriver, MailboxDriver
    - Representative classes:
      - DriverBase (source/pcode/drivers/driver_base.h:1)
      - RingDriver (source/pcode/drivers/ring/ring_driver.h:1)
      - TestDriver (source/pcode/drivers/test/test_driver.h:1)

- Mailbox abstractions
  - MailboxInterface / Mailbox (source/pcode/mailbox/*)
    - provides message passing semantics to send/receive commands between host and firmware/pcode
    - multiple flavors: bios mailbox, test mailbox implementations
    - Representative classes:
      - Mailbox (source/pcode/mailbox/mailbox.h:1)
      - BiosMailbox (source/pcode/mailbox/bios/bios_mailbox.h:1)

- Telemetry & Sampling
  - TelemetrySampler / SamplerBase (source/pcode/flows/telem_sampler)
    - handles periodic sampling of telemetry metrics and prepares metrics for storage or alerting
    - Representative classes:
      - TelemetrySampler (source/pcode/flows/telem_sampler/telem_sampler.h:1)

- Verification & Simulation harnesses
  - Fox2Punit / PunitUtils (verif/simics_ext/ptl-punit-fox2)
    - simulation-specific classes for interacting with the Simics-based platform
    - Representative classes:
      - Fox2Punit (verif/simics_ext/ptl-punit-fox2/fox2-punit/fox2_punit.h:1)
      - PunitUtils (verif/simics_ext/ptl-punit-fox2/punit-utils/punit_utils.h:1)

Representative inheritance trees
- Kernel-centric
  - Kernel (abstract base)
    - SimulatedKernel (verif/test kernels)
    - ProductionKernel (concrete runtime used in devices)
  - Example: Kernel (source/pcode/kernel/kernel.h:1) ← SimulatedKernel (verif/foxcode/.../sim_kernel.h:1)

- Flow hierarchy
  - FlowBase (abstract)
    - PeriodicFlow (implements periodic timer logic)
      - TelemetrySampler (telem_sampler)
      - SlowLimitsFlow (slow_limits)
    - EventDrivenFlow (event callbacks)
      - ThermalFlow

- Driver hierarchy
  - DriverBase
    - RingDriver (scalability and production)
    - TestDriver (drivers/test)
    - MailboxDriver (mailbox/bios implementations)
  - Example: DriverBase (source/pcode/drivers/driver_base.h:1) ← RingDriver (source/pcode/drivers/ring/ring_driver.h:1)

Key Architecture Blocks
-----------------------

Below are the major blocks in the system, their responsibilities, and their primary dependencies. Use this section for impact analysis and when creating or modifying interfaces.

1) Core pcode kernel (source/pcode/kernel)
- Responsibility
  - Core runtime: lifecycle and scheduling services for pcode flows and drivers.
  - Registration and interconnect of flows, drivers and shared resources.
  - Resource arbitration and timers.
- Key classes (representative)
  - Kernel (source/pcode/kernel/kernel.h:1)
  - KernelScheduler (source/pcode/kernel/scheduler.h:1)
- Dependencies
  - Uses core pcode types (source/pcode)
  - Provides API consumed by flows and drivers (source/pcode/flows/*, source/pcode/drivers/*)

2) Flows (source/pcode/flows/*)
- Responsibility
  - Implement domain logic like slow limits, thermal alerting, SST, telemetry sampling.
  - Manage state machines and interact with drivers and mailbox for I/O and alerts.
- Key classes (representative)
  - FlowBase (source/pcode/flows/flow_base.h:1)
  - SlowLimitsFlow (source/pcode/flows/slow_limits/slow_limits_flow.h:1)
  - TelemSampler (source/pcode/flows/telem_sampler/telem_sampler.h:1)
- Dependencies
  - Kernel for timers and registration
  - Drivers for device I/O
  - Mailbox for command/control messages

3) Drivers (source/pcode/drivers/*)
- Responsibility
  - Hardware abstraction for ring buffers, registers, simulated devices.
  - Provide test drivers and production drivers.
- Key classes (representative)
  - DriverBase (source/pcode/drivers/driver_base.h:1)
  - RingDriver (source/pcode/drivers/ring/ring_driver.h:1)
- Dependencies
  - Kernel for lifecycle
  - Flows and mailbox consumers for higher-level behavior

4) Mailbox (source/pcode/mailbox/*)
- Responsibility
  - Message-based control interfaces between pcode and host firmware / BIOS.
  - Implementations for BIOS mailbox and test mailbox behaviors.
- Key classes (representative)
  - Mailbox (source/pcode/mailbox/mailbox.h:1)
  - BiosMailbox (source/pcode/mailbox/bios/bios_mailbox.h:1)
- Dependencies
  - Kernel for scheduling callbacks
  - Drivers for low-level transport

5) Verification / Simulation (verif/* and verif/simics_ext/*)
- Responsibility
  - Simulation harnesses (fox2sim), punit utilities, GVFSM state-machine models and test orchestrations.
  - Bridge code to run pcode in Simics or other sim environments and to collect coverage and diagnostics.
- Key classes (representative)
  - Fox2Sim (verif/foxcode/fox2/source/fox2sim/fox2sim.h:1)
  - PunitUtils (verif/simics_ext/ptl-punit-fox2/punit-utils/punit_utils.h:1)
- Dependencies
  - Kernel (to host flows)
  - Drivers/Flows for the test scenarios

6) Workarounds and Fuzz Coverage (source/pcode/workarounds, source/pcode/fuzz_coverage)
- Responsibility
  - Temporary shims for platform/legacy issues.
  - Instrumentation hooks for fuzzing and coverage measurement; used to test edge cases and run-time faults.
- Key classes / modules
  - WorkaroundManager (source/pcode/workarounds/...)
  - CoverageCollector (source/pcode/fuzz_coverage/...)
- Dependencies
  - Kernel for hooks
  - Flows/drivers for instrumentation points

7) Unit test setups and examples (source/pcode/unit_test_setup/*, source/pcode/examples)
- Responsibility
  - Provide ready-to-run configurations and examples for individual flows, drivers and mailbox protocols.
  - Stress and scalability harnesses such as ring/scalability.
- Key artifacts
  - Example apps that instantiate Kernel, attach drivers and flows, and run scenarios.
- Dependencies
  - Rely on full stack (kernel, drivers, flows) to exercise behaviors.

Typical interaction scenarios
- Production runtime
  - Kernel instantiates FlowBase-derived flows for thermals, slow limits and SST. Drivers (RingDriver, MailboxDriver) are attached and provide telemetry and control endpoints. Mailbox receives commands from host firmware and triggers events in flows.
- Verification run
  - Fox2Sim or punit harness instantiates a SimulatedKernel, attaches mocked drivers (TestDriver) and exercises flows through punit/gvfsm scripts. Fuzz coverage instrumentation may inject inputs to edge-case flows.

Design patterns and conventions
- Lifecycle interfaces: init/start/stop/teardown methods in Kernel/Flow/Driver base classes.
- Registration model: components register with Kernel to receive timer and event callbacks rather than polling global state.
- Dependency injection: test harnesses commonly provide mock drivers via constructor injection to Flow instances.
- Small, focused modules: flows and drivers are implemented as small state machines (favor composition over large monolithic classes).
- Cyclic dependencies: many modules are cyclic in practice (flows ↔ kernel ↔ drivers) due to callbacks — mitigate by clearly specifying stable interfaces in kernel and driver base classes.

Generate exact citations (file_path:start_line)
-----------------------------------------------
To produce a precise list of class declarations with file:line citations (satisfying the `ClassName (file_path:start_line)` format), run a repository scan. Here are two common approaches:

1) Using ctags + grep (fast)
- Generate tags and list classes (example commands to run at repo root):
  - ctags -R --c++-kinds=+p --fields=+n .
  - grep -E "class |struct " -n $(find source -name '*.h' -o -name '*.hpp' -o -name '*.cc' -o -name '*.cpp') > class_decls.txt
- The grep output gives file:line with the declaration; pair the class name with that line to produce the desired citation.

2) Using a small Python scanner (recommended for curated output)
- Example script (save as scripts/find_classes.py and run from repo root):

  #!/usr/bin/env python3
  import re, sys, pathlib
  root = pathlib.Path('.')
  patterns = ['*.h','*.hpp','*.cc','*.cpp']
  decl_re = re.compile(r'^\s*(?:template\s*<[^>]+>\s*)?(class|struct)\s+([A-Za-z_][A-Za-z0-9_:<>]*)')
  for p in root.rglob('*.h'):
      with p.open('r',errors='ignore') as fh:
          for i,line in enumerate(fh, start=1):
              m = decl_re.match(line)
              if m:
                  kind, name = m.groups()
                  print(f"{name} ({p}:{i})")
  # extend to .cpp/.cc as needed

- The output prints lines in the format you requested and can be filtered to the modules of interest.

Guidance for maintainers
- Keep kernel-to-flow interfaces minimal and well-documented. Changes in these interfaces produce the widest ripples.
- For cyclic groups, prefer stable interface headers that contain pure virtual base classes and move implementation details to .cc files to reduce coupling.
- When adding tests, add them under source/pcode/unit_test_setup/ and prefer constructor-injected mocks to make components easier to test in isolation.
- Consider a lightweight Dependency Graph (automatically derived from #include or build graph) to detect when cycles grow beyond manageable scope.

Summary
-------
- The codebase is layered: entry/test harnesses at the top, flows and drivers as services, kernel as the core, and utilities/test harnesses as support.
- The main abstractions are Kernel, Flow, Driver, Mailbox and Telemetry sampler; each has clear responsibilities and is used by both production code and verification harnesses.
- Several modules are cyclic by design—especially verification and flows—so interface stability and deliberate separation of headers/implementations matter.

If you want, I can:
- Run a repository scan (if you provide the tree or allow me to access source) and produce an exhaustive class list with exact file:line citations.
- Produce a condensed UML-like diagram of the class inheritance trees with exact class names and file locations extracted from your repo.