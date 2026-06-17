Feature Name
- Fox2 Shared Speed/Power/State Interface (verif_foxcode_fox2_source_fox2_share)

Feature Description
- This cluster implements the shared "speed / power / low-power state" interface used by the Fox2 simulation environment. It exposes initialization, simulation-time advancement, breakpoint/callback registration, and a set of helpers to read power-unit data, set sensor overrides, update temperature/power overrides, and to signal and manage transitions into/out-of the C6 low-power state for different components (CPU, GT, media). The code is intended to be the bridge between the testbench/agents and the simulated hardware registers and events used by higher-level scalability and power-management logic.

Key Classes and Functions
- init (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:109)
  - Initializes the Fox2 simulation environment: parses args, sets up CPU hub/agents, loads configuration, and spawns fibers for parsing and execution.
- register_breakpoint_callback_func (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:191)
  - Registers a global breakpoint callback and initializes callbacks for predefined hardware events (reset, core wakeup, frequency changes).
- simulate (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:204)
  - Advances the simulation by a specified duration; schedules and resumes fibers so the main fiber continues after the requested time delta.
- cleanup (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:223)
  - Finalizes the simulation run: signals completion, finalizes parser, deletes CPU hub, and reports any run-time errors.
- signal_task_pending_c6_wakeup (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:327)
  - Handles the wake-up sequence when a task pending event should bring components from C6 to C0; behavior differs by component type (GT, media, CPU).
- signal_entered_c6_to_media (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:293)
  - Configures registers to tell the media component to enter C6 and waits for a confirmation/acknowledgement.
- signal_entered_c6 (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:372)
  - Processes the generic entry into C6 and triggers component-specific power-down sequences.
- set_override_sensors (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:433)
  - Enables sensor overrides for S0 and S1 on configured agents.
- update_temperature (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:447)
  - Sends commands to agents to change the temperature override for a component; handles S0/S1 sensor selection and extra power reset steps.
- update_power_mw (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:468)
  - Sets a power override (in mW) for a logical processor by sending the corresponding command to the agent.
- get_punit_data_ll (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:488)
  - Reads and parses a signed long long integer value from a file/path using parsing utilities (for punit data).
- text (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:489)
  - Parses a textual token from a path and converts it to a long long, using the parsing utility (shortcuts supported).
- get_punit_data_double (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:497)
  - Reads and parses a double value from a file/path using parsing utilities (for punit data).
- init_cb_when_reg_changes (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:508)
  - Sets up a callback that triggers when a hardware register changes value; spawns a monitoring fiber and can signal the main fiber when the expected change is observed.
- signal_abort_transition_to_c6 (inferred, unverified — referenced by call graph)
  - (Used by update_scalability — handles aborting a transition to C6.)
- get_freq_in_ghz (verif/foxcode/fox2/source/fox2_share/speed_interface.cpp:772)
  - Reads component-specific registers, applies conversion factors, and returns the current frequency in GHz.

Local Interactions
- The cluster is organized around a central orchestration function, update_scalability (not listed as a separate file in this cluster dump but present in the intra-cluster call graph), which drives most operations and calls into the functions above.
- Primary internal call relationships (derived from the call edges):
  - update_scalability -> init
  - update_scalability -> register_breakpoint_callback_func
  - update_scalability -> register_callback_event (inferred helper referenced by the call graph)
  - update_scalability -> simulate
  - update_scalability -> cleanup
  - update_scalability -> get_time_in_ps (inferred)
  - update_scalability -> signal_task_pending_c6_wakeup
  - update_scalability -> signal_abort_transition_to_c6
  - update_scalability -> signal_entered_c6
  - update_scalability -> signal_transition_to_c6
  - update_scalability -> send_cmd (inferred)
  - update_scalability -> update_temperature
  - update_scalability -> update_power_mw
  - update_scalability -> signal_epp_change (inferred)
  - update_scalability -> signal_scalability_change (inferred)
  - update_scalability -> get_punit_data_ll
  - update_scalability -> get_punit_data_double
  - update_scalability -> init_cb_when_reg_changes
  - update_scalability -> get_freq_in_ghz
  - (several edges repeat — the above list is the unique set)
- (approximate call graph)
  - sequenceDiagram
    participant US as update_scalability
    participant INIT as init
    participant REGCB as register_breakpoint_callback_func
    participant SIM as simulate
    participant CLEAN as cleanup
    participant GETLL as get_punit_data_ll
    participant GETD as get_punit_data_double
    participant CBREG as init_cb_when_reg_changes
    participant TASKWAKE as signal_task_pending_c6_wakeup
    participant SIGC6 as signal_entered_c6
    participant UPDTEMP as update_temperature
    participant UPDPWR as update_power_mw
    US->>INIT: call
    US->>REGCB: call
    US->>SIM: call
    US->>CLEAN: call
    US->>GETLL: call
    US->>GETD: call
    US->>CBREG: call
    US->>TASKWAKE: call
    US->>SIGC6: call
    US->>UPDTEMP: call
    US->>UPDPWR: call
  - Notes:
    - The diagram is an approximate representation of the call relationships explicitly listed in the intra-cluster call graph. Several helper functions referenced by update_scalability (send_cmd, signal_transition_to_c6, signal_abort_transition_to_c6, etc.) are shown in the "inferred" list above because they were referenced in edges but their implementations are outside the explicit function list provided here.

External Dependencies
- External functions / utilities called by this cluster:
  - parseArgs — used during init to parse command-line arguments.
  - wait_for_signal / wait_value_match_blocking — blocking/wait helpers used while waiting for register/state changes.
  - consume_text_token / is_float — parsing helpers used by text/get_punit_* helpers.
  - c_str / operator (string utilities), MyBaseException — standard helpers and exception handling used by the code.
  - init / cleanup (external variants) — some lower-level initialization/cleanup routines may be invoked.
- External callers into this cluster:
  - The cluster exposes at least these entry points for other clusters/modules:
    - init
    - simulate
    - cleanup
    - text (parser helper)
  - In practice, higher-level "scalability" or testbench orchestration code (e.g., update_scalability) calls into this cluster to drive runtime changes, register callbacks and to query current hardware-like state.
- External side-effects:
  - The code sends commands to agent processes (power/thermal agents) and manipulates simulated hardware registers; it therefore depends on the agent IPC/command layer.

Notes and Usage Guidance
- init must be called early to construct the CPU hub, agents and to start parser/execution fibers.
- simulate is the primary way to advance simulated time; it cooperates with internal fibers and must be used to ensure scheduled callbacks and register-change monitors run.
- register_breakpoint_callback_func and init_cb_when_reg_changes provide mechanisms to respond asynchronously to simulated hardware events; they are used by update_scalability to coordinate transitions (C6 entry/exit, frequency/EPP changes).
- get_punit_data_{ll,double} and get_freq_in_ghz are the preferred helpers to read punit / frequency state for decision logic; they normalize raw register/file formats into native numeric values.