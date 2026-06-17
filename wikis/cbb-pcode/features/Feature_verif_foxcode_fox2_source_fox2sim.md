Feature Name
- FOX2SIM — Fox2 simulation core: expression evaluation, CPU hub and mailbox setup, CLR handling, and voltage‑frequency (V/F) curve checking (verif/foxcode/fox2/source/fox2sim).

Feature Description
- This cluster implements the core simulation and utilities used by the Fox2 verification environment. It provides:
  - An expression evaluation subsystem with a set of specialized expression nodes (random Gaussian generator, bit popcount, abs, and type conversions).
  - CpuHub initialization and mailbox registration, and fast-path aggregation of hardware signals for the simulation fabrics.
  - The CLR (Clock Limiting Ratio) fiber that drives C-state / PLL and frequency ratio updates.
  - Server / client entry points used to run the simulator or serve simulation requests.
  - A VFCurveChecker utility and supporting functions to build, validate and subtract voltage–frequency (V/F) curves, compute ITD fixes, frequency→ratio conversions, and query supported temperature ranges.
  - PHY helper code (DekelPHY) for power/PLL handling.

Key Classes and Functions
- center (verif/foxcode/fox2/source/fox2sim/expressions.h:540)
  - Part of the expressions collection — defines expression node classes such as NRANDOM (Gaussian random), PopCnt, Abs, and conversion nodes.
- max_sigmas (verif/foxcode/fox2/source/fox2sim/expressions.h:540)
  - Represents a grouping/definition of expression classes for statistical/random operations and conversions.
- sigma (verif/foxcode/fox2/source/fox2sim/expressions.h:540)
  - Related expression definitions for distribution/variance parameters used by NRANDOM, etc.
- get_expression_constant (verif/foxcode/fox2/source/fox2sim/expressions.h:115)
  - Fetches named constants used by expressions — includes project defines, die/fuse settings and pcode constants; throws if a constant is missing.
- aggregate_all_bits (verif/foxcode/fox2/source/fox2sim/client_pcode_fastpath.cpp:95)
  - Aggregates hardware status and request signals into fast-path global registers and wires up watchers/fibers to propagate events from subunits (PKGC, CCF, HWP, TP, ...).
- register_mailboxes (verif/foxcode/fox2/source/fox2sim/cpu_hub_register_mailboxes.cpp:103)
  - Registers mailbox instances with CpuHub to enable communication for GT driver, BIOS, PECI and other components.
- init (verif/foxcode/fox2/source/fox2sim/cpu_hub.cpp:114)
  - CpuHub initialization routine: waits for configuration lock, selects die, registers CPU agent, initializes fabrics, SVID block, power and thermal modules, mailboxes and drop‑ins.
- clr_fiber (verif/foxcode/fox2/source/fox2sim/clr.cpp:77)
  - Main fiber loop for CLR management: handles C-state transitions, PLL lock/unlock, and frequency ratio updates based on system state/config.
- client_main (verif/foxcode/fox2/source/fox2sim/fox2.cpp:167)
  - Client-mode entry: validates inputs, initializes metadata & CpuHub, loads modules, parses config, and runs a simulation session.
- server_main (verif/foxcode/fox2/source/fox2sim/fox2.cpp:319)
  - Server-mode entry: creates/listens on TCP socket, forks child handlers for clients, and manages concurrent simulation requests.
- get_baseline_voltage (verif/foxcode/fox2/source/fox2sim/vf_curve_checker.h:17)
  - VFCurveChecker API: retrieve baseline voltage for a given frequency/operating point.
- get_itd_fix (verif/foxcode/fox2/source/fox2sim/vf_curve_checker.h:22)
  - Compute ITD (internal thermal derating) fixes applied to voltage/frequency curves.
- freq_ghz_to_ratio (verif/foxcode/fox2/source/fox2sim/vf_curve_checker.h:27)
  - Convert frequency in GHz to internal ratio units used elsewhere in the simulator.
- obtain_vf_curve_checker (verif/foxcode/fox2/source/fox2sim/vf_curve_checker.h:35)
  - Factory/accessor for obtaining a VFCurveChecker instance; includes helpers for supported temperature ranges.
- which_phy (verif/foxcode/fox2/source/fox2sim/dekel_phy.h:23)
  - DekelPHY constructor/init helpers: register and configure PHY registers and asynchronous response handlers for power & PLL operations.

Local Interactions
- The V/F curve utilities are tightly coupled: subtract_curves drives most of the V/F computations and delegates to many helpers. The primary local call relationships (extracted from the intra-cluster graph) center on a subtract_curves flow that calls into the VFCurveChecker API and curve‑building helpers:
  - subtract_curves → get_baseline_voltage
  - subtract_curves → get_itd_fix
  - subtract_curves → freq_ghz_to_ratio
  - subtract_curves → obtain_vf_curve_checker
  - subtract_curves → get_coldest_supported_temperature (inferred from obtain_vf_curve_checker helpers)
  - subtract_curves → get_hottest_supported_temperature (inferred)
  - subtract_curves → build_baseline_v_f_curve
  - subtract_curves → build_itd_curve
  - subtract_curves → fill_voltages_entire_curve
  - subtract_curves → fill_voltages_line_segment
  - subtract_curves → l2p_ccp_id
  - subtract_curves → gt
  - subtract_curves → utility functions: empty, min, max
  - subtract_curves → verification helpers: VERIFY_THAT, ASSERT
  - subtract_curves → VFCurveChecker (construction / use)

(approximate call graph)
sequenceDiagram
  Note over subtract_curves: (approximate call graph)
  subtract_curves->>get_baseline_voltage: query baseline V
  subtract_curves->>get_itd_fix: compute ITD adjustments
  subtract_curves->>freq_ghz_to_ratio: convert freq→ratio
  subtract_curves->>obtain_vf_curve_checker: get checker / temp range
  subtract_curves->>build_baseline_v_f_curve: construct baseline curve
  subtract_curves->>build_itd_curve: construct ITD curve
  subtract_curves->>fill_voltages_entire_curve: fill voltages across curve
  subtract_curves->>fill_voltages_line_segment: fill segment voltages
  subtract_curves->>l2p_ccp_id: map IDs
  subtract_curves->>VERIFY_THAT: sanity checks
  subtract_curves->>ASSERT: hard assertions

Notes:
- The diagram and listed edges are drawn directly from the intra-cluster call edges and represent the dominant internal flow for V/F curve processing. Other interactions (e.g., between CpuHub init, mailbox registration, and aggregation) are present but not expanded into the sequence for brevity.
- Expression subsystem: expression node classes (center / sigma / max_sigmas group) and get_expression_constant are used by expression parsing/evaluation paths (these are utility components referenced by expression parsing and evaluation entry points such as parse_expression and value — those are external callers into this cluster).

External Dependencies
- Callers into this cluster (external entry points that invoke code here):
  - get_registered_agents
  - sensitivity_list
  - d2d_qch_fiber
  - clear_on_warm_reset
  - parse_expression
  - value
  - get_type
  - fox2_main
  - is_logical_module_id_exists
  - register_registers_container

- External systems and modules this cluster calls:
  - ComputeModule (power/fabric compute interactions)
  - PowerModule (power domain control & queries)
  - cold_reset_all_regs (reset helpers)
  - create_reg64_from_hi_and_lo (register helpers)
  - get_c0_scalable_clocks_total (clock/frequency helpers)
  - simtime_t_to_string (time formatting utilities)
  - is_64bit_msgc_register_by_name (register introspection)
  - ccp_type (platform/CCP type helpers)
  - sensitivity_list (sensitivity management helper)
  - gt_present (graphics/GT presence query)

Operational notes and responsibilities
- The cluster provides both interactive (client_main) and daemon (server_main) entry points — the server uses networking and forking to serve remote simulation requests; client_main is the typical local runner.
- CpuHub::init is the bootstrap entry that brings together hardware fabrics, power/thermal subsystems, and mailbox wiring. register_mailboxes and aggregate_all_bits are part of wiring up inter-component communication and efficient event propagation.
- The V/F curve utilities are used for validating and deriving voltage/frequency operating points, including temperature‑dependent ITD corrections — they are central to tests that compare expected and measured curves (subtract_curves flow).
- The expressions subsystem (expressions.h) provides small but important primitives used throughout the simulation for computed values inside pcode/expressions and verification checks.

If you want, I can:
- Expand the call graph to include CpuHub initialization and mailbox/fast-path interactions, or
- Produce an API summary page for the VFCurveChecker and its common usage patterns (inputs/outputs/examples).