# Hardware Feature Wiki: Multi-phase Reset FSM

## Feature Overview

The **Multi-phase Reset FSM** models multiple finite state machines (FSMs) that collaboratively manage complex reset sequences in hardware. This feature is pivotal in devices where resets are not simple and require orchestration of multiple phases or subsystems. It ensures that the hardware components transition gracefully through clearly defined states during initialization, runtime reconfiguration, or error recovery.

The primary purpose of this feature is to guarantee system stability and to prevent data corruption or inconsistent states during operations that involve resets. It achieves this by handling reset signals at various granularity levels (register, field, bank) while coordinating the sequence using state machines.

---

## Implementation Summary

The **Multi-phase Reset FSM** is implemented using several DML (Device Modeling Language) templates that define parameters, methods, and interactions. Key templates and their contributions:

- **`ia_dvfs_driver`**: Acts as the core FSM, containing initialization (idle), event handlers, and various transition mechanisms.
- **`osdml_reset` and derivatives** (`osdml_field`, `osdml_bank`, `osdml_sticky`): Provide methods and parameters to handle reset signals, including hard and soft resets, with support for specific reset modes.
- **`multibits_side_rst_field`**: Implements the actual hardware reset action, toggling signals and logging state transitions for debugging and traceability.
- **`osdml_no_reset` and `providing_[cdb|osdml]_legacy_reset`**: Ensure compatibility with systems lacking explicit reset signals or legacy infrastructure.
- **`generated_reset_strict_check`**: Verifies if the system is using defined reset templates, enforcing strict adherence to reset policies.

These DML nodes collaborate to form layers of control over reset pathways, ensuring flexibility while maintaining rigorous state transitions.

---

## Register / Interface Map

| **Name**                 | **Type**       | **Purpose**                                                                 |
|--------------------------|----------------|-----------------------------------------------------------------------------|
| `wp_download_trigger`    | FSM Event      | Trigger for initiating the reset sequence                                  |
| `inc_phase_trigger`      | FSM Event      | Increment phase trigger to progress through multi-phase reset              |
| `dec_phase_trigger`      | FSM Event      | Decrement phase trigger for regressive state transitions                   |
| `osdml_bank_reset_signal`| Field/Parameter| Interface for creating soft and hard reset signals in banks                |
| `set_val` / `get_val`    | Methods        | Getter/setter for reset-related parameter manipulation (e.g., reset state) |
| `target_ip.reset_toggled`| Field Metric   | Indicates whether the reset line was toggled for a specific field/device   |

---

## Behaviour Description

### General Operation
The **Multi-phase Reset FSM** manages a series of hardware reset states through a predefined sequence that can vary depending on the system requirements. The sequence involves phases such as initialization, preparation, increment, decrement, and completion.

### State Transition Description
1. **Idle State**: The FSM starts in an idle state, listening for a `wp_download_trigger` event.
2. **Preparation Phase**: When triggered, the FSM signals hardware components to enter the preparation phase, logging any reset toggles.
3. **Increment Phase**: The `inc_phase_trigger` advances FSM states step-by-step, orchestrating hardware readiness.
4. **Decrement Phase**: If required, the `dec_phase_trigger` moves the FSM in reverse, handling fallback scenarios.
5. **Completion**: Ensures all hardware components have completed their reset, and the FSM transitions back to idle.

Events such as `go_inc_ack` and `go_unprep_ack` signify phase-specific acknowledgements, ensuring synchronization before subsequent transitions.

---

## Sequence Diagram

sequenceDiagram
    participant Software as SW
    participant ResetFSM
    participant HardwareBlock as HW

    SW->>ResetFSM: wp_download_trigger
    ResetFSM->>HW: Send prepare_reset
    HW-->ResetFSM: go_prep_ack
    SW->>ResetFSM: inc_phase_trigger
    ResetFSM->>HW: Increment phase
    HW-->ResetFSM: go_inc_ack
    SW->>ResetFSM: dec_phase_trigger
    ResetFSM->>HW: Decrement phase
    HW-->ResetFSM: go_dec_ack
    ResetFSM->>SW: Reset sequence complete

---

## Software Programming Guide

To interact with the **Multi-phase Reset FSM**, developers must follow these steps:

1. **Initialization**:
    - Configure FSM parameters such as `osdml_reset_signal` and bind any custom hardware templates.
    - Enable event logging if debugging is required.

2. **Trigger Reset Sequences**:
    - Use the `wp_download_trigger` event to initiate a reset sequence.
    - Progress through states using `inc_phase_trigger` or `dec_phase_trigger` as required.

3. **Monitor Acknowledgements**:
    - Investigate state-specific acknowledgements like `go_prep_ack` and `go_inc_ack` to ensure the system is synchronized.

4. **Error Handling**:
    - Implement fallback or retry logic in case a state does not acknowledge completion within a predefined timeout.

5. **System Cleanup**:
    - Ensure the FSM returns to the idle state after the reset process to prepare for any subsequent triggers.

---

## Notes / Limitations

- **Simulation-specific Behaviors**: Some interactions (e.g., `osdml_no_reset`) are provided for legacy simulation models and may not match real hardware behavior.
- **Unimplemented Methods**: While most interaction points (like `write_action`) have full implementations, others are placeholders for customizable logic.
- **Concurrency Issues**: Care must be taken to ensure only one reset sequence runs at a time to avoid hardware conflicts.

This feature's success hinges on strict adherence to the defined state transition mechanisms and active monitoring of acknowledgements during operation.