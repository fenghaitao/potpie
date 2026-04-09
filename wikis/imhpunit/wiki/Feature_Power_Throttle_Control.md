# Power Throttle Control

## Feature Overview

The **Power Throttle Control** feature is designed to manage CPU throttling mechanisms to enforce power and thermal limits efficiently. It provides the ability to dynamically adjust power usage by throttling the processor's performance when specific thermal or power thresholds are breached. The feature plays a critical role in ensuring system reliability, energy efficiency, and thermal stability, especially in high-performance and constrained environments.

By leveraging various hardware registers and signals, this feature monitors real-time conditions, implements throttling, and provides indications related to thermal or power events. It supports fast-response mechanisms such as pulse-width modulation (PWM) control and event-driven fast path adjustments.

---

## Implementation Summary

The **Power Throttle Control** feature is implemented through several key components in the system's design:

### DML Components
1. **Banks and Registers:**
   - `io_regs`: Contains multiple registers that control and monitor throttling statuses (e.g., thresholds, indications, and masks).
   - Registers such as `IO_ACCUMULATED_THROTTLE_CYCLES`, `IO_THROTTLE_PWM_CONFIG`, and `IO_FASTPATH_THERMAL` are critical for configuring and logging throttle behavior.

2. **Ports:**
   - `i_punit_interdie_pmax_hard_throttle`: Handles hard-throttle signals for inter-die communication.
   - `i_punit_interdie_pmax_pwm_throttle`: Deals with PWM throttle assertions and de-assertions.

3. **Event Triggers:**
   - `pmax_pwm_throttle_trigger`: Manages timed updates related to throttle cycles and handles fast-path activation logic.

4. **Callbacks:**
   - Active registers `IO_THROTTLE_SIGNALS_OVERRIDE` and `IO_THROTTLE_INDICATIONS` include `write_action` methods that alter behavior based on changes in register values.

These components, working together, allow for modular, event-driven throttling control, supported by hardware-assisted thermal and power management.

---

## Register / Interface Map

| **Name**                        | **Type**       | **Purpose**                                                                 |
|----------------------------------|----------------|-----------------------------------------------------------------------------|
| `IO_ACCUMULATED_THROTTLE_CYCLES`| Register       | Tracks cumulative throttle cycles for monitoring and reporting.             |
| `IO_FASTPATH_THERMAL`           | Register       | Provides fast response indications for throttle-related events.             |
| `IO_LOCAL_THROTTLE_MASK`        | Register       | Configures which throttle sources affect local throttle logic.              |
| `IO_THROTTLE_CONFIG`            | Register       | Stores throttle slice configurations and legacy assignments.                |
| `IO_THROTTLE_PWM_CONFIG`        | Register       | Controls PWM throttle behavior and Pmax threshold mapping.                  |
| `i_punit_interdie_pmax_hard_throttle` | Port       | Manages hard throttle assertions and de-assertions.                         |
| `i_punit_interdie_pmax_pwm_throttle` | Port       | Handles PWM throttle assertions and signaling.                              |
| `pmax_pwm_throttle_trigger`     | Event          | Handles timers and threshold bursts in fast-path scenarios.                 |

---

## Behaviour Description

The **Power Throttle Control** feature operates in a sequence of steps, as outlined below:

1. **Initial Register Configuration:**
   - Hardware initializes throttle-related registers (e.g., thresholds, masks) at runtime or boot-up.
   - `IO_THROTTLE_CONFIG` and `IO_LOCAL_THROTTLE_MASK` enable selective routing of throttle sources.

2. **Event Monitoring:**
   - The `i_punit_interdie_pmax_hard_throttle` and `i_punit_interdie_pmax_pwm_throttle` ports monitor changes in the system's thermal or power profiles.
   - Signals are raised or lowered based on measured parameters (e.g., power surges or thermal hotspots).

3. **Trigger Event Execution:**
   - When a significant event occurs, the `pmax_pwm_throttle_trigger` is engaged, updating accumulated throttle cycles and comparing them to fast-path thresholds.
   - Fast-path thresholds may trigger a quick thermal response by modifying `IO_FASTPATH_THERMAL`.

4. **Register Updates and Overrides:**
   - Through `write_action`, developers can dynamically update configuration-related registers to override default throttling behavior (e.g., disable specific sources, inject throttle events manually).

5. **PWM Control and Fast-Path Adjustments:**
   - PWM control, implemented via `IO_THROTTLE_PWM_CONFIG`, provides fine-grained performance modulation.
   - Fast-path activations occur via `IO_THROTTLE_INDICATIONS` when thresholds are crossed rapidly, optimizing response times.

6. **Deassertion and Cleanup:**
   - When conditions normalize, signals are lowered, and timers are deactivated.
   - Accumulated cycles and registers are updated to reflect the reset state.

---

## Sequence Diagram

```mermaid
sequenceDiagram
    participant Software
    participant Registers
    participant Signals
    participant EventTrigger
    Software->>Registers: Initialize thresholds and configurations
    Registers->>Signals: Monitor for thermal/power events
    Signals->>EventTrigger: Raise "pmax_pwm_throttle" signal
    EventTrigger->>Registers: Update "ACCUMULATED_THROTTLE_CYCLES"
    Registers->>Software: Indicate fast-path throttle event
    Software->>Signals: Lower throttle signal when conditions stabilize
    Signals->>Registers: Update "INDICATIONS" and reset status
```

---

## Software Programming Guide

The **Power Throttle Control** feature can be used as follows:

1. **Initialization:**
   - Configure threshold registers (`IO_THROTTLE_CONFIG`, `IO_THROTTLE_FP_THRESHOLD`) based on expected power/thermal limits.
   - Set up appropriate masks in `IO_LOCAL_THROTTLE_MASK` to define source routing.

2. **Runtime Operation:**
   - Constantly poll `IO_THROTTLE_INDICATIONS` for changes.
   - React to throttle indications based on the PWM status (`IO_THROTTLE_PWM_CONFIG`).
   - Use `IO_FASTPATH_THERMAL` for high-priority, low-latency thermal events.

3. **Cleanup:**
   - Clear accumulated cycles by resetting `IO_ACCUMULATED_THROTTLE_CYCLES`.
   - Ensure all signal paths are deasserted and normalization is restored before halting the feature.

---

## Notes / Limitations

- **Simulation-Specific Behavior:**
  - Throttling durations in simulation may not accurately represent real-world performance due to inherent timing discrepancies.
  - Fast-path triggers depend on the precise tuning of `pmax_pwm_throttle_trigger`.

- **Unimplemented Stubs:**
  - Some registers and methods may lack software-accessible callouts depending on hardware revisions.
  
- **Cautions for Manual Overrides:**
  - Direct manipulation of `IO_THROTTLE_SIGNALS_OVERRIDE` may interfere with automated processes. Use with care in runtime environments.