Feature: verif_foxcode_fox2_source_fox2sim_thermal
===================================================

Feature Name
------------
Thermal simulation and sensor management for FOX2 platform

Feature Description
-------------------
This feature implements the thermal modeling, sensor emulation, and thermal coupling infrastructure used by the FOX2 simulator. It:

- Runs the main thermal simulation loop that computes on-die energy generation, inter-module heat transfer, and time-stepped temperature updates.
- Manages creation, conversion, override and reporting of thermal sensors (IA cores, GT, CCF, SA, etc.), including conversion to register formats (SVID), validity flags, and agent overrides.
- Initializes thermal coupling graph (resistances/capacitances) between die modules and supports component-based thermal topology (capacitors/resistors).
- Provides tools to compute effective thermal resistances by injecting heat and simulating to steady state.
- Produces thermal statistics, updates hardware registers, and interfaces with other simulator modules (compute/power) to reflect thermal state in the simulated platform.

This feature solves the problem of accurately modelling chip temperatures and sensor behavior in the silicon validation environment, enabling thermal-aware verification (e.g., power/thermal co-sim, SVID register updates, sensor overrides).

Key Classes and Functions
-------------------------
- thermal_model_fiber (verif/foxcode/fox2/source/fox2sim/thermal/thermals.cpp:434)  
  Main thermal simulation loop that iteratively calculates energy generation, heat transfer between modules, and temperature updates. Reports temperatures, power statistics, and updates SVID registers.

- init_thermal_coupling_die (verif/foxcode/fox2/source/fox2sim/thermal/thermals.cpp:212)  
  Initializes thermal coupling between die modules (IA, GT, SA, RING) based on configurable resistance values and platform-specific connectivity rules.

- calc_thermal_resistence (verif/foxcode/fox2/source/fox2sim/thermal/thermals.cpp:356)  
  Calculates thermal resistance for a target module by simulating heat injection and transfer until steady-state is reached. Returns a temperature map representing thermal resistance values.

- size (verif/foxcode/fox2/source/fox2sim/thermal/cptm.h:21)  
  Accessor for the number of thermal components (capacitors/resistors) used by the component-based thermal model (CPTM). Enforces configuration locking and component list access.

- agent_do_command (verif/foxcode/fox2/source/fox2sim/thermal/thermals.h:29)  
  Declares private interfaces and command handling for the Thermals class (command/agent integration).

- create_all_sensors (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.cpp:319)  
  Instantiates all thermal sensors in the system (IA cores, GT, CCF, SA sensors). Iterates hardware modules and creates sensor objects linked to their registers.

- create_sensor (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.cpp:234)  
  Creates and configures an individual thermal sensor instance: translator selection, fuse checks, register mapping. Skips creation for non-functional hardware.

- set_sensor_temperature (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.cpp:167)  
  Sets a sensor's temperature value applying noise, bias and random delay. Validates input ranges, handles sleep states, and updates hardware registers.

- set_sensor_temperature (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.h:61)  
  Header declaration for sensor temperature management; part of the AllThermalSensors interface (conversion, overrides, register access).

- cal_to_raw (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.h:72)  
  Convert calibrated temperature to raw register format used by SVID / sensor registers.

- agent_do_command (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.h:77)  
  Agent command hooks for thermal sensor subsystem (overrides, commands from testbench).

- is_overridden (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.h:80)  
  Interface to determine whether a sensor is being forced/overridden by an agent or test.

- get_override_temperature (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.h:81)  
  Return the override temperature value for a sensor when one is active.

- is_bypassed (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.h:82)  
  Query whether a sensor is bypassed (disabled) through configuration/fuse.

- atom_min_max_calc_and_report_sensors (verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.cpp:453)  
  Aggregates Atom CCP core temperatures to calculate min/max values and updates specific hardware registers, including validity flags.

- AllThermalSensors (implied across thermal_sensors.h/.cpp)  
  Aggregator class that creates, stores and updates all sensor objects. Manages conversion, overrides, and the per-sensor register mappings.

Local Interactions
------------------
The cluster's internal control flow centers on the thermal fiber (thermal_model_fiber) and a final-statistics cleanup fiber. The call graph (approximate) is dominated by cleanup/reporting interactions invoked near simulation end, and by sensor creation / update flows.

(approximate call graph)
- final_stats_cleanup_fiber → find_capacitor_module (inferred, unverified)
- final_stats_cleanup_fiber → size (verif/foxcode/fox2/source/fox2sim/thermal/cptm.h:21)
- final_stats_cleanup_fiber → get_resistors (inferred, unverified)
- final_stats_cleanup_fiber → AllThermalSensors (constructor / methods) (inferred, unverified)
- final_stats_cleanup_fiber → report_all_to_sensors (inferred, unverified)
- final_stats_cleanup_fiber → agent_do_command (verif/foxcode/fox2/source/fox2sim/thermal/thermals.h:29)
- final_stats_cleanup_fiber → has_module (inferred, unverified)
- final_stats_cleanup_fiber → die_module (inferred, unverified)
- final_stats_cleanup_fiber → num_modules (inferred, unverified)
- final_stats_cleanup_fiber → any_module (inferred, unverified)
- final_stats_cleanup_fiber → parallel_hc (inferred, unverified)
- final_stats_cleanup_fiber → Thermals (class, inferred)
- final_stats_cleanup_fiber → oo (logging/output, inferred)
- final_stats_cleanup_fiber → dump_thermal_table_and_dot (inferred, unverified)
- final_stats_cleanup_fiber → print_summary_table (inferred, unverified)
- final_stats_cleanup_fiber → print_dot_graph (inferred, unverified)
- final_stats_cleanup_fiber → agent_reg (inferred, unverified)
- final_stats_cleanup_fiber → init_thermal_coupling_die (verif/foxcode/fox2/source/fox2sim/thermal/thermals.cpp:212)
- final_stats_cleanup_fiber → init_thermal_coupling_cptm (inferred, unverified)
- final_stats_cleanup_fiber → cptm_connect_die_to_given (inferred, unverified)
- final_stats_cleanup_fiber → calc_thermal_resistence (verif/foxcode/fox2/source/fox2sim/thermal/thermals.cpp:356)
- final_stats_cleanup_fiber → calc_thermal_resistence_all (inferred, unverified)
- final_stats_cleanup_fiber → thermal_model_fiber (verif/foxcode/fox2/source/fox2sim/thermal/thermals.cpp:434)

Notes:
- The thermal_model_fiber is the active simulation loop; it updates module temperatures and calls into sensor update/reporting routines (e.g., set_sensor_temperature and AllThermalSensors methods) to reflect current temperatures in registers. These specific calls are part of the cluster’s operational flow and are represented above where they appear in the collected call edges or are inferred from surrounding responsibilities.
- create_all_sensors and create_sensor are used during initialization to instantiate the sensor objects that thermal_model_fiber later updates.

External Dependencies
---------------------
This thermal cluster integrates with and depends on several external simulator subsystems, and exposes entry points used by other components:

Called by / Entry points (external callers into this cluster)
- is_overridden (sensor override queries)
- init (thermal initialization hook)
- get_capacitors (CPTM / component lists)
- set_sensor_temperature (external tests/agents may set sensors)
- get_override_temperature (override query)
- ThermalSensor (sensor class usage)
- die_module, has_module, num_modules, any_module (topology/board queries)

Calls made by this cluster to external modules
- ComputeModule (fetch energy / activity data used to compute heat generation)
- PowerModule (power inputs / contributions to thermal model)
- ccp_type (platform-specific core-package type queries)
- gt_present (detect graphics/GT presence on die)
- set_curr_fiber_identity (simulation fiber/task management)
- simulation_run_completed_time (timing / simulation lifecycle)
- finalize_pass (end-of-run finalization hooks)
- get_total_stress_var (stress/aging inputs to model, inferred)
- wait_changed_blocking (synchronization primitives)
- what (debugging/logging utilities)

Implementation / Behavioral Notes
-------------------------------
- Sensor handling supports overrides, noise/bias models, and validity/bypass behavior. Sensors convert physical temperatures into hardware register values (SVID/raw) via cal_to_raw and similar helpers.
- Thermal coupling is modeled both at a die-to-die module level (init_thermal_coupling_die) and via component-based CPTM elements (capacitors/resistors). The size accessor provides safe access to CPTM component counts.
- Thermal resistance calculation for a module is implemented by injecting heat and simulating until steady state (calc_thermal_resistence), useful for building coupling tables or diagnostics.
- At end-of-simulation, final_stats_cleanup_fiber orchestrates cleanup, statistics collection, thermal table/dot dump, and may re-run coupling/resistance computations for reporting.

See Also / Files of Interest
----------------------------
- verif/foxcode/fox2/source/fox2sim/thermal/thermals.cpp
- verif/foxcode/fox2/source/fox2sim/thermal/thermals.h
- verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.cpp
- verif/foxcode/fox2/source/fox2sim/thermal/thermal_sensors.h
- verif/foxcode/fox2/source/fox2sim/thermal/cptm.h

This page summarizes the thermal simulation feature in the FOX2 simulator: the runtime model, sensor emulation, coupling initialization and resistance calculation utilities, and how they integrate with the rest of the verification environment.