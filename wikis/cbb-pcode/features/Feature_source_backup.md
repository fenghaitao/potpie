Feature Name
- Workpoint/DVFS Backup Manager

Feature Description
- This cluster implements the backup and management layer for workpoints used by the DVFS (Dynamic Voltage and Frequency Scaling) subsystem. It provides:
  - helper accessors to pick the final ratio, voltage and power-state for a workpoint (DVFSDescriptor helpers),
  - an AbstractDVFS interface describing workpoint lifecycle and control operations (clock control, voltage shutdown/turn-on, request handling),
  - a templated DVFS class implementing the interface,
  - the workpoint commit entry used by the rest of the system when a computed workpoint must be applied.
- The code in this cluster is responsible for validating and applying workpoint requests, exposing low-level controls (stop/start clocks, force-zero, voltage controls), and exposing the state needed by higher-level planners (via getters such as get_voltage, ratio, ps). It is typically invoked by routines that calculate the final workpoint (e.g., calculate_last_workpoint) and must interact with external helpers/assertions and timing/sampling utilities.

Key Classes and Functions
- get_final_ratio (source/backup/workpoint.h:183)
  - Helper method in DVFSDescriptor to obtain the final frequency ratio selected for a workpoint. Used by the workpoint calculation and commit logic.
- get_final_voltage (source/backup/workpoint.h:184)
  - Helper method in DVFSDescriptor to obtain the final voltage for a workpoint.
- get_final_ps (source/backup/workpoint.h:185)
  - Helper method in DVFSDescriptor to obtain the final power state (ps) for a workpoint.
- get_voltage (source/backup/workpoint.h:200)
  - Part of the AbstractDVFS interface; returns the current/target voltage associated with the workpoint or device.
- can_consume_request (source/backup/workpoint.h:202)
  - AbstractDVFS virtual method: query whether the DVFS instance can accept a pending workpoint request.
- set_new_request (source/backup/workpoint.h:203)
  - AbstractDVFS virtual method: submit a new workpoint request to the DVFS instance.
- set_block_commit (source/backup/workpoint.h:204)
  - AbstractDVFS virtual method: temporarily block commits (used during complex sequences).
- set_workpoint_request_descriptor (source/backup/workpoint.h:205)
  - AbstractDVFS virtual method: attach/replace the descriptor describing the requested workpoint.
- get_workpoint_request_descriptor (source/backup/workpoint.h:206)
  - AbstractDVFS virtual method: retrieve the current request descriptor.
- stop_clk (source/backup/workpoint.h:207)
  - AbstractDVFS virtual method: stop the device/cluster clock as part of a workpoint transition.
- start_clk (source/backup/workpoint.h:208)
  - AbstractDVFS virtual method: start the clock after a transition.
- shutdown_voltage (source/backup/workpoint.h:209)
  - AbstractDVFS virtual method: shutdown the voltage rail for a device as part of a transition.
- turn_on_voltage (source/backup/workpoint.h:210)
  - AbstractDVFS virtual method: turn the voltage rail back on.
- force_all_zero (source/backup/workpoint.h:211)
  - AbstractDVFS virtual method: force unit(s) registers/state to zero (used in safe shutdown or reset sequences).
- workpoint_commit (source/backup/workpoint.h:493)
  - High-level commit routine in the GVFSM/workpoint layer. Implements the actual sequence to apply a calculated workpoint, checks application readiness, and performs reset/exit calculations as required.

Notes on classes:
- The file defines DVFSDescriptor helper methods (get_final_*), an AbstractDVFS interface declaring the virtual methods above, and a templated DVFS class that implements that interface for concrete units. The templated DVFS class provides wiring between the generic commit semantics and platform-specific operations (clock/voltage accessors, fuses, configuration).

Local Interactions
- The dominant local driver is calculate_last_workpoint, which coordinates final workpoint selection and then queries/applies functionality in this cluster.
- Known intra-cluster call relationships (from the cluster call graph):
  - calculate_last_workpoint → get_final_ratio
  - calculate_last_workpoint → get_final_voltage
  - calculate_last_workpoint → get_final_ps
  - calculate_last_workpoint → get_voltage
  - calculate_last_workpoint → can_consume_request
  - calculate_last_workpoint → set_new_request
  - calculate_last_workpoint → set_block_commit
  - calculate_last_workpoint → set_workpoint_request_descriptor
  - calculate_last_workpoint → get_workpoint_request_descriptor
  - calculate_last_workpoint → stop_clk
  - calculate_last_workpoint → start_clk
  - calculate_last_workpoint → shutdown_voltage
  - calculate_last_workpoint → turn_on_voltage
  - calculate_last_workpoint → force_all_zero
  - calculate_last_workpoint → get_c_dyn (inferred, unverified)
  - calculate_last_workpoint → get_conductivity (inferred, unverified)
  - calculate_last_workpoint → get_reference_current (inferred, unverified)
  - calculate_last_workpoint → get_scaled_activity_factor (inferred, unverified)
  - calculate_last_workpoint → ratio (inferred usage)
  - calculate_last_workpoint → voltage (inferred usage)
  - calculate_last_workpoint → ps (inferred usage)
  - calculate_last_workpoint → rhs (inferred usage)
  - calculate_last_workpoint → set_unit_config (inferred, unverified)
  - calculate_last_workpoint → init_from_electrical_fuses (inferred, unverified)
  - calculate_last_workpoint → workpoint_commit
  - calculate_last_workpoint → is_workpoint_applied (inferred, unverified)
  - calculate_last_workpoint → calculate_first_workpoint (inferred, unverified)
  - calculate_last_workpoint → set_reset_exit_in_rv (inferred, unverified)

(approximate call graph)
Note: the following sequence diagram only includes call edges present in the provided intra-cluster graph. Other interactions are noted above as inferred.
```mermaid
sequenceDiagram
    participant Calc as calculate_last_workpoint
    participant GFR as get_final_ratio
    participant GFV as get_final_voltage
    participant GFP as get_final_ps
    participant GV  as get_voltage
    participant CCR as can_consume_request
    participant SNR as set_new_request
    participant SBC as set_block_commit
    participant SWD as set_workpoint_request_descriptor
    participant GWD as get_workpoint_request_descriptor
    participant STP as stop_clk
    participant STR as start_clk
    participant SDV as shutdown_voltage
    participant TOV as turn_on_voltage
    participant FAZ as force_all_zero
    participant WPC as workpoint_commit

    Calc->>GFR: query final ratio
    Calc->>GFV: query final voltage
    Calc->>GFP: query final power-state
    Calc->>GV: query device voltage
    Calc->>CCR: check request consumption
    Calc->>SNR: submit new request
    Calc->>SBC: block commits
    Calc->>SWD: set request descriptor
    Calc->>GWD: get request descriptor
    Calc->>STP: stop clocks
    Calc->>STR: start clocks
    Calc->>SDV: shutdown voltage
    Calc->>TOV: turn on voltage
    Calc->>FAZ: force all zero
    Calc->>WPC: perform workpoint commit
```

External Dependencies
- External callers into this cluster (entry points):
  - ps, ratio, get_voltage, voltage, calculate_last_workpoint, rhs, calculate_first_workpoint, set_reset_exit_in_rv, is_workpoint_applied
  - These are higher-level planners and helpers that compute the desired workpoint and invoke this module for validation and application.
- Calls made from this cluster to external modules (exports/outs):
  - result, operator, size, ps, set_workpoint, get_voltage, RASSERT, sample_tsc, calculate_last_workpoint, value
  - Typical uses:
    - Assertions and platform helpers: RASSERT
    - Timing/sampling: sample_tsc
    - External state/result reporting: set_workpoint, result
    - Accessors and utilities: get_voltage (may call out to lower-level voltage driver), ps, size/value helpers, overloaded operators
- Configuration/fuse inputs:
  - init_from_electrical_fuses and set_unit_config concepts are used during workpoint calculation — these may read platform fuse/config data provided elsewhere.

Practical Notes for Maintainers
- The AbstractDVFS interface centralizes workpoint lifecycle controls; new DVFS-backed units should implement that interface (templated DVFS class provides an example).
- calculate_last_workpoint is the central consumer of the helpers in this cluster. Changes to the commit sequence (workpoint_commit) or the clock/voltage control APIs must be coordinated with callers that calculate/apply workpoints.
- Many functions in this cluster are thin connectors to hardware/platform drivers (shutdown_voltage/turn_on_voltage, stop/start clocks); ensure those driver contracts (latency, ordering) are respected when modifying commit logic.