# Thermal Telemetry

## Feature Overview

The **Thermal Telemetry** feature provides hardware temperature monitoring and data collection capabilities for thermal management purposes. It enables real-time tracking of device temperature profiles to ensure optimal performance and avoid overheating or thermal damage. This capability is critical for maintaining device reliability, especially under heavy computational loads or within high-thermal environments, by supporting active cooling mechanisms and emergency thermal throttling.

Thermal Telemetry acts as the cornerstone for thermal monitoring systems by exposing temperature data to both hardware controllers and software through accessible interfaces.

---

## Implementation Summary

The **Thermal Telemetry** feature is implemented through a collection of DML templates and logic entities responsible for interfacing with temperature monitoring hardware, data processing, and event handling. Below is a breakdown of the key components:

1. **`_bar_bank` and `_bar_bank_io`:**
   - These templates model the banking mechanisms for telemetry access. 
   - The `bank_matches` method in `_bar_bank` matches temperature telemetry requests with specific Function ID (FID) and BAR (Base Address Register) numbers, ensuring targeted hardware telemetry access.
   - The `io_memory_access` method in `_bar_bank_io` provides generic memory-mapped I/O support for telemetry-related accesses.
   
2. **`_fsm_delayed_event`:**
   - This template facilitates deferred handling of telemetry-related state machine events. A parent FSM (Finite State Machine) is referenced to monitor thermal telemetry events and perform associated operations.
   
3. **`_fsm_qualname`:**
   - Provides debug and logging support for identifying thermal telemetry-related events. It enhances the visibility of event flow by associating FSM states with human-readable qualifier names.

4. **`_log_dst`:**
   - This module logs changes to telemetry data, specifically noting transitions that could trigger high-temperature warnings or error conditions.

These entities work together to gather temperature data from sensors, manage data access through banking mechanisms, and process telemetry events with state-driven logic.

---

## Register / Interface Map

| **Name**         | **Type**            | **Purpose**                                                                    |
|-------------------|---------------------|--------------------------------------------------------------------------------|
| `bank_matches`    | Shared method       | Verifies compatibility of telemetry requests with specified bank settings.     |
| `io_memory_access`| Shared method       | Provides generic I/O memory access for telemetry data.                         |
| `qualname`        | Method             | Identifies the human-readable state or event qualifier for debugging/logging.  |
| `log_value`       | Method             | Logs telemetry-related data changes, specifically highlighting critical states.|

---

## Behaviour Description

The Thermal Telemetry feature operates as follows:

1. **Initialisation:**
   - The `_bar_bank` template initializes banking mechanisms, setting up Function IDs (FIDs) and BAR mappings for accessing the thermal registers.
   - A parent Finite State Machine (`_fsm_delayed_event`) initializes, adopting a reference relationship to the thermal event handlers.

2. **Data Access:**
   - For any temperature read or write operation, the `io_memory_access` method in `_bar_bank_io` is invoked, fetching or updating thermal telemetry data through memory-mapped I/O registers.
   - Requests are validated through the `bank_matches` method, ensuring only applicable banks respond to the telemetry query.

3. **Event Handling:**
   - Temperature changes that warrant state transitions generate delayed events through `_fsm_delayed_event`. The FSM processes the event ID and triggers relevant handlers to perform thermal actions (e.g., active cooling, throttling).

4. **Logging and Debugging:**
   - Temperature telemetry changes are logged using `log_value` in `_log_dst`. These logs capture critical transitions (e.g., thresholds crossed) for analysis.
   - A `qualname` lookup associates readable event identifiers with state transitions for easier debugging and system visibility.

---

## Sequence Diagram

```mermaid
sequenceDiagram
    participant Software
    participant HardwareController
    participant TelemetryBank
    participant FSM
    participant Logger
    
    Software->>+HardwareController: Request temperature data
    HardwareController->>+TelemetryBank: Check bank_matches (FID, BAR)
    note right of TelemetryBank: Valid bank mapped
    
    TelemetryBank->HardwareController: Temp data
    HardwareController->Software: Return telemetry metrics
    
    TelemetryBank->>+FSM: Trigger high-temp event
    FSM->>FSM: Qualify state transition
    FSM->>Logger: Log telemetry event (log_value)
```

---

## Software Programming Guide

To use the **Thermal Telemetry** feature in firmware or driver development, follow these steps:

1. **Initialization:**
   - Configure the `_bar_bank` templates with the appropriate FID and BAR mappings.
   - Instantiate the `_fsm_delayed_event` and link it to the parent telemetry FSM.

2. **Temperature Data Access:**
   - Use I/O memory transactions through `io_memory_access` to read or update temperature telemetry data. Ensure the `bank_matches` method resolves telemetry query address ranges.

3. **Event Handling:**
   - Register FSM handlers for temperature-related events such as high-temperature warnings or failures.
   - Implement cooling or throttling routines to react to these events.

4. **Logging/Debugging:**
   - Monitor log outputs generated from the `log_value` method to audit telemetry changes and handle critical state transitions.

5. **Cleanup:**
   - Clean up allocated resources (e.g., FSM instances and BAR mappings) to avoid memory leaks or dangling references after the feature is deactivated.

---

## Notes / Limitations

- Simulation environments may lack realistic temperature sensor data, simulating temperature profiles instead.
- The `_fsm_qualname` template is noted for memory leaks, as referenced in the comment. Avoid destroying devices attached to the FSM without explicitly freeing string resources.
- The `_bar_bank` and `_bar_bank_io` methods require correct configuration before use, or their default behaviours may limit functionality.
- Ensure all logging mechanisms (`_log_dst`) are functioning; disable unsupported simulation-level logs as required.

---