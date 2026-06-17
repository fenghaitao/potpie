Feature Name
- verif_foxcode_fox2_source_fox2sim_power_modules

Feature Description
- This cluster implements a simulated power-management subsystem used by the fox2 simulation and verification framework. It models per-module voltage/frequency control, leakage/active power, thermal energy flow (heat capacity, conductivity, energy exchange), stress accumulation, and sensor reporting. The code provides:
  - runtime state for a PowerModule (voltage, frequency, current, temperature, stress),
  - APIs for setting and querying voltage/frequency/VID configuration,
  - thermal update and finalization passes used during simulation ticks,
  - integration with an agent/command interface and with temperature sensors.

Key Classes and Functions
- PowerModule (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:1)
  - Container for module runtime state and behavior (voltage, freq, thermal state, sensors). Many of the functions below are implemented as methods or helpers for PowerModule.
- add_sensor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:41)
  - Registers a temperature sensor for the module and ties simulation temperature updates to the sensor interface.
- agent_do_command (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:46)
  - Handles commands from the agent interface (reads/writes related to the power module). Facilitates runtime control and reporting.
- set_voltage_adaptor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:54)
  - Configures the module’s voltage adaptor parameters and wiring between module state and system-level voltage control.
- set_freq (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:64)
  - Sets module frequency, updates associated state and recomputes dependent quantities (power, thermal rates).
- set_voltage (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:82)
  - Sets module voltage (or VID), updates power and thermal implications.
- get_voltage (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:99)
  - Returns the current module voltage (used by other components and tests).
- get_current (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:106)
  - Returns simulated current draw for the module.
- set_vid_config (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:114)
  - Configures VID table / mapping used by the module to translate VIDs to voltages.
- calc_voltage_floor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:128)
  - Computes a safe voltage floor given workload, timing, and thermal constraints (used in DVFS decisions).
- power_created_pass (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:135)
  - Called during the simulation pass when power values are created/propagated. Integrates power into thermal accumulators.
- energy_cross_pairs (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:141)
  - Handles pairwise energy transfers between modules/dies (conductive heat exchange computations).
- finalize_pass (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:153)
  - Finalizes thermal and power state for the time step (updates temperatures, records final state, reports to sensors).
- get_temperature (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:158)
  - Returns module temperature for external queries or sensor updates.
- get_heat_cap (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:165)
  - Returns computed heat capacity for the module (used in thermal integration).
- get_die_module_relative_conductivity_weight (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:171)
  - Provides weighting factors for cross-module/die conductivity calculations.

Local Interactions
- init_all_modules is the central initialization routine that wires together modules and runs initialization passes. According to the intra-cluster call graph, init_all_modules calls many of the functions in this cluster:
  - init_all_modules -> module_logical_ia (inferred, unverified)
  - init_all_modules -> module_gt_slice (inferred, unverified)
  - init_all_modules -> PowerModule (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:1)
  - init_all_modules -> set_voltage_adaptor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:54)
  - init_all_modules -> summary_table_header (inferred, unverified)
  - init_all_modules -> summary_table_line (inferred, unverified)
  - init_all_modules -> get_dot_label (inferred, unverified)
  - init_all_modules -> add_sensor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:41)
  - init_all_modules -> get_heat_cap (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:165)
  - init_all_modules -> clip_ar (inferred, unverified)
  - init_all_modules -> nominal_ar (inferred, unverified)
  - init_all_modules -> override_watch_fiber (inferred, unverified)
  - init_all_modules -> calc_leakage_power (inferred, unverified)
  - init_all_modules -> calc_active_power (inferred, unverified)
  - init_all_modules -> calc_stress (inferred, unverified)
  - init_all_modules -> calc_voltage_floor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:128)
  - init_all_modules -> recalc_power (inferred, unverified)
  - init_all_modules -> report_temperature_to_sensors (inferred, unverified)
  - init_all_modules -> power_created_pass (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:135)
  - init_all_modules -> finalize_pass (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:153)
  - init_all_modules -> agent_reg (inferred, unverified)
  - init_all_modules -> agent_writable_reg (inferred, unverified)
  - init_all_modules -> init_module (inferred, unverified)
  - init_all_modules -> init_fivrimonupdater_for_module (inferred, unverified)
  - init_all_modules -> add_sensor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:41) [duplicate in input list]
  - init_all_modules -> set_voltage_adaptor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:54) [duplicate]
  - init_all_modules -> calc_voltage_floor (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:128) [duplicate]
  - init_all_modules -> power_created_pass (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:135) [duplicate]
  - init_all_modules -> finalize_pass (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:153) [duplicate]
  - init_all_modules -> get_temperature (verif/foxcode/fox2/source/fox2sim/power_modules/power_modules.h:158)

(approximate call graph)
- Mermaid sequence (approximate call graph)
  - Note: diagram captures explicit call edges from the provided call list. Other relationships are labeled "(inferred, unverified)".

  sequenceDiagram
    participant Init as init_all_modules
    participant PM as PowerModule
    participant SetVA as set_voltage_adaptor
    participant AddS as add_sensor
    participant GHC as get_heat_cap
    participant CVF as calc_voltage_floor
    participant PCP as power_created_pass
    participant FNL as finalize_pass
    participant GT as get_temperature

    Init->>PM: create/initialize (verif/.../power_modules.h:1)
    Init->>SetVA: set_voltage_adaptor (verif/.../power_modules.h:54)
    Init->>AddS: add_sensor (verif/.../power_modules.h:41)
    Init->>GHC: get_heat_cap (verif/.../power_modules.h:165)
    Init->>CVF: calc_voltage_floor (verif/.../power_modules.h:128)
    Init->>PCP: power_created_pass (verif/.../power_modules.h:135)
    Init->>FNL: finalize_pass (verif/.../power_modules.h:153)
    Init->>GT: get_temperature (verif/.../power_modules.h:158)
    %% several calls to other helpers (inferred, unverified)

External Dependencies
- External functions and services this cluster calls:
  - get_itd_fix (external utility; used for timing/thermal calculations)
  - ps (external power-state helper)
  - freq_ghz_to_ratio (frequency conversion helper)
  - wait_for_signal (synchronization primitive)
  - is_overridden (configuration/state query)
  - VERIFY_THAT (test/assert helper)
  - get_capacitors (thermal/capacitance helper)
  - set_sensor_temperature (sensor interface used to publish temperature)
  - set_increment (metric/statistics helper)
  - get_baseline_voltage (baseline voltage lookup)

- External callers into this cluster (entry points from outside):
  - set_module_vid_config
  - PowerModule (constructor/creator from other parts of the system)
  - set_freq
  - nominal_ar
  - set_voltage_adaptor
  - set_voltage
  - set_module_freq
  - summary_table_header
  - summary_table_line
  - finalize_pass

Notes and Usage
- This cluster is primarily a simulation backend: its public functions allow other subsystems (agents, testbenches, higher-level power managers) to set frequency/voltage and to read back voltage/current/temperature.
- Thermal flows are computed in distinct passes (creation of power, cross-pair energy exchange, finalization) so the sequence of calls matters during a simulation tick.
- When extending or instrumenting this code, pay attention to:
  - ordering of initialization (init_all_modules) and the registration of sensors and agents,
  - consistency between VID tables (set_vid_config) and voltage adaptor wiring (set_voltage_adaptor),
  - thread/synchronization boundaries if simulation is parallelized (wait_for_signal and similar primitives are used).