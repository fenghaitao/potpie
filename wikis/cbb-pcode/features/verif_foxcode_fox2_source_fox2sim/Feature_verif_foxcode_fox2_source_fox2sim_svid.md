Feature: verif_foxcode_fox2_source_fox2sim_svid

Feature Name
- SVID (Serial VID) Simulator and Dispatcher for platform Voltage Regulators (VRs)

Feature Description
- This cluster implements a software model of the platform SVID interface and the Voltage Regulator (VR) behavior used by the Power Control Unit (PCU) and other power-management components in the verification environment.
- It solves two main problems:
  1. Emulating the SVID protocol and command handling path: receiving VID/RV commands from the PCU or testbench, validating and dispatching them over a modeled wire interface, and applying wire delays/command semantics (FAST, DECAY, SLOW).
  2. Modeling VR physical behavior: stepping the VR output voltage toward a target using slew/decay rules, tracking dwell/settle conditions, sampling IMON (current monitor) with noise/clipping, and reporting status/settled bits back to consumers.
- The implementation supports multiple platform VRs, configurable VR properties (virtual rails, IMON enablement), power gating interfaces, and statistics for preemption/standby behavior. It is used by higher-level test agents and platform power-management code to exercise voltage transitions and observe resulting system behavior.

Key Classes and Functions
- vr_stepper_fiber (verif/foxcode/fox2/source/fox2sim/svid/svid_vr.cpp:82)
  - The voltage-stepper fiber that models a VR’s analog behavior. Tracks current voltage vs. target, enforces slew rates, dwell and settle times, handles decay-to-zero semantics, updates registers and issues settled notifications.
- vr_cr_access_fiber (verif/foxcode/fox2/source/fox2sim/svid/svid_block.cpp:324)
  - Main processing loop that handles incoming SVID commands from the PCU/agents. Decodes commands (VID writes, state queries), performs validation, and calls into the stepper/dispatch logic.
- svid_dispatcher_tv_fiber (verif/foxcode/fox2/source/fox2sim/svid/svid_dispatcher.cpp:184)
  - Dispatcher fiber that monitors requested voltages (RV) and policy constraints. Validates requests, updates target voltage state, and notifies the issuing fiber to place the command on the simulated wire.
- issue_svid_tv_to_wire_fiber (verif/foxcode/fox2/source/fox2sim/svid/svid_dispatcher.cpp:290)
  - Fiber that waits for dispatcher notifications and then encodes/places SVID commands onto the emulated wire with appropriate timing semantics for FAST/DECAY/SLOW commands.
- create_configurable_platform_vrs (verif/foxcode/fox2/source/fox2sim/svid/svid_block.cpp:43)
  - Factory/configuration function that creates platform VR objects according to predefined defaults or explicit configuration, including special handling for virtual rails and IMON configuration.
- set_stepper_target (verif/foxcode/fox2/source/fox2sim/svid/svid_block.h:35)
  - Public/private method declarations used by the PcuSvidBlock to control stepper targets and related VR management interfaces (ramp control, enable/disable, wire-delay emulation).
- vid_to_mv (verif/foxcode/fox2/source/fox2sim/svid/svid_vr.h:38)
  - Conversion utilities and VR information helpers: convert VID codes <-> millivolts/voltage units, format VID strings, and initialize VR configuration values.
- imon_update_fiber (verif/foxcode/fox2/source/fox2sim/svid/svid_block.cpp:608)
  - Fiber that periodically samples VR IMON (current monitor), applies configured noise/clipping, updates IO registers, and models wire/notification delays.
- vr_disable (verif/foxcode/fox2/source/fox2sim/svid/svid_block.h:40)
  - Interface/functionality to disable VR outputs, used by power-gating and higher-level power-management control.
- vr_enable_blocking (verif/foxcode/fox2/source/fox2sim/svid/svid_block.h:41)
  - Blocking enable routine to bring a VR online (used by gating/ungating sequences where a caller needs synchronous confirmation).
- gate_power (verif/foxcode/fox2/source/fox2sim/svid/voltage_adaptor.h:42)
  - Power-gating helper that transitions a power module/VR into a gated state, used by platform power adaptor logic.
- locate_driving_platform_vr (verif/foxcode/fox2/source/fox2sim/svid/svid_block.cpp:183)
  - Maps a functional domain (IA, GT, SA, ANA, etc.) to the platform VR driving that domain and issues domain-specific configuration commands.
- set_stepper_target (verif/foxcode/fox2/source/fox2sim/svid/svid_block.cpp:494)
  - Implementation-level routine that decodes an incoming VID command and sets the VR stepper target; applies validation, statistics updates (standby, preemption), and simulates wire effects.
- locate_driving_platform_svid_address (verif/foxcode/fox2/source/fox2sim/svid/svid_block.cpp:109)
  - Utility to locate the SVID address associated with a power module & cluster.
- ungate_power (verif/foxcode/fox2/source/fox2sim/svid/voltage_adaptor.h:45)
  - Complementary method to gate_power; powers-on a module and can trigger blocking ramps or synchronous sequences.

Local Interactions
- High-level flow (approximate):
  - svid_dispatcher_tv_fiber watches for RV/request changes → when valid, it calls/updates set_stepper_target to set the VR target → svid_dispatcher notifies issue_svid_tv_to_wire_fiber to place the command on the wire → vr_cr_access_fiber (PCU-facing processor) receives and decodes commands, updating VR registers/state → vr_stepper_fiber runs continuously per-VR, moving the actual voltage toward the target and asserting settled/dwell behavior → imon_update_fiber samples currents and updates monitors.

- Explicit intra-cluster call edges provided (selected):
  - is_decay_vid_to_zero → SvidVR
  - is_decay_vid_to_zero → agent_reg
  - is_decay_vid_to_zero → vr_stepper_fiber
  - is_decay_vid_to_zero → issue_banias_warning
  - is_decay_vid_to_zero → set_settled_bit_and_issue_fp_to_pcode
  - is_decay_vid_to_zero → init_vr_regs_defaults
  - is_decay_vid_to_zero → vid_to_mv / vid_to_v / v_to_vid / vid_to_str
  - is_decay_vid_to_zero → report_per_vr_power_W
  - recalc_voltage_and_set_to_module → svid_vr_by_address
  - recalc_voltage_and_set_to_module → ps
  - recalc_voltage_and_set_to_module → VoltageAdaptor
  - recalc_voltage_and_set_to_module → set_power_gate_mode / issue_output_ramp_blocking / track_inputs_fiber
  - set_power_gate_mode → SvidVR / ps / VoltageAdaptor

- (approximate call graph)
  - sequenceDiagram (approximate call graph)
    PCU->>svid_dispatcher_tv_fiber: request RV / VID
    svid_dispatcher_tv_fiber->>set_stepper_target: validate & set target
    set_stepper_target->>issue_svid_tv_to_wire_fiber: notify to issue wire command
    issue_svid_tv_to_wire_fiber->>vr_cr_access_fiber: place SVID on wire (wire emulation)
    vr_cr_access_fiber->>vr_stepper_fiber: update target/reg state
    vr_stepper_fiber->>imon_update_fiber: informs of voltage change (affects IMON)
    imon_update_fiber->>IO/Registers: publish IMON updates
  - Note: The diagram shows the primary flow based on provided edges; many helper utilities (VID <-> mV conversions, init/config functions, warnings, statistics updates) are invoked along the path (labeled as inferred where not explicitly listed).

- Observations:
  - is_decay_vid_to_zero is a hot spot: it touches VR data structures, the stepper, register initialization, conversions, warnings, and the settled-bit logic. This function coordinates decay-to-zero transitions and their side effects.
  - Power-gate logic (set_power_gate_mode, recalc_voltage_and_set_to_module) interacts with the VoltageAdaptor and SvidVR objects and can synchronously invoke blocking ramp or gating sequences; those paths are used when gating/ungating platforms.

External Dependencies
- Callers into this cluster (external entry points):
  - ps (power system / platform services)
  - locate_svid_register
  - vid (top-level VID/command sources)
  - SVID_Adapter
  - svid_vr_by_address
  - max (utility)
  - set_stepper_target (public API)
  - report_per_vr_power_W
  - SvidVR (constructor/manager)
  - VoltageAdaptor

- External calls made by this cluster:
  - ps (platform/power services) — e.g., queries for module / fuse safe values
  - weighted_avg (statistics/utilities)
  - operator (utilities/operators)
  - get_fuse_safe (fuse/voltage safety helpers)
  - set_module_vid_config (platform config)
  - PowerModule (power-module interfaces)
  - wait_for_signal / wait_bit_fall_blocking / release (synchronization primitives)
  - issue_non_tcm_do_parser_line (external logging / parser invocation)

Notes and Implementation Concerns
- Timing semantics: the code models multiple timing domains — dispatcher/command timing, wire transfer delays, VR slew and dwell times, and IMON sampling intervals. Tests must account for modeled delays and the difference between logical command acceptance and physical voltage settling.
- Validation & safety: set_stepper_target and dispatcher perform request validation. The vid_to_mv / conversion helpers are central; any change there affects all voltage calculations.
- Power gating interactions are intertwined with the SVID model; gating transitions may synchronously call blocking ramp/enable functions, so care must be taken when invoking from test sequences to avoid deadlock.
- Extensibility: create_configurable_platform_vrs centralizes VR creation and is the primary place to inject custom VR models (e.g., to test different slew rates, IMON behavior, or virtual rails).

If you need a focused view (e.g., only the VR stepper/settling behavior or only the wire/dispatcher path), I can generate narrower diagrams and call chains for that area.