# Timers and Events Hardware Feature

## 1. Feature Overview

The **Timers and Events** hardware feature allows implementing and managing various timer mechanisms and event-driven interactions, such as idle timers and state transitions. It facilitates precise hardware-aware time tracking and reactive behavior driven by events or signals. This feature ensures reliable task scheduling and state handling for power management, performance tuning, and idle state transitions of hardware subsystems.

The feature is particularly useful in managing low-power states, clock synchronization, and event-triggered mechanisms for efficient hardware operation.

---

## 2. Implementation Summary

The **Timers and Events** feature is implemented using a combination of registers, ports, and active objects across multiple hardware banks. These components operate in synergy to configure, enable, and manage the timers and signal-based event mechanisms.

### Key Nodes:
1. **Registers**:
   - `IO_CRYCLK_TIMER_COMMAND`: Responsible for enabling/disabling the crystal clock timers and setting timeout configurations.
   - `start_pmsync_handshake`: A control signal for initiating handshake events between subsystems.
   - Additional registers such as `SB_BRIDGE_SOURCE_TRANSLATION_TX_*` and `GLOBAL_PKG_C_S_CONTROL_REGISTER` provide auxiliary control for coordinated event signaling.

2. **Ports**:
   - `start_pmsync_handshake` implements event signaling methods like `signal_raise` and `signal_lower`.

3. **Active Register Callbacks**:
   - The `write_register` callback for `IO_CRYCLK_TIMER_COMMAND` works with a timer management module (`idle_timer`) to handle post-timer actions.

---

## 3. Register / Interface Map

| **Name**                          | **Type**        | **Purpose**                                                                                  |
|------------------------------------|-----------------|----------------------------------------------------------------------------------------------|
| `IO_CRYCLK_TIMER_COMMAND`          | Register        | Configures crystal clock timers (set time, enable/disable functionality).                    |
| `start_pmsync_handshake`           | Port            | Provides methods to raise or lower handshake signals for event-based state changes.          |
| `hwrs_pmsync_handshake_done`       | Connection      | Indicates the completion of a Pmsync handshake interaction.                                  |
| `SB_BRIDGE_CLOCK_GATING`           | Register        | Manages clock gating configurations for Sideband Bridge components.                         |
| `DEVICE_DEDICATED_IDLE_DURATION_CFG` | Register        | Configures idle durations impacting timer-driven power states.                               |

---

## 4. Behaviour Description

The **Timers and Events** feature operates through coordinated interactions among its nodes, following these key steps:

1. **Timer Configuration**:
   - The software writes the timeout value and enables the desired crystal clock timer via the `IO_CRYCLK_TIMER_COMMAND` register.
   - Once a timer is enabled, the `write_register` callback calculates the timeout using the TSC (Time Stamp Counter) and posts the timer with `idle_timer.post_timer`.

2. **Timer Activation**:
   - The timer remains active until the specified timeout, after which the `idle_timer` triggers the callback function.
   - For explicitly disabled timers, the associated timer is canceled (`idle_timer.cancel_timer`).

3. **Event Signals**:
   - Using the `start_pmsync_handshake` port, the `signal_raise` method can notify a system-wide state change (e.g., Pmsync initiation).
   - If the handshake completion is required, the `hwrs_pmsync_handshake_done` connection is lowered to indicate readiness, leading to further Pmsync events.

4. **Idle and Run States**:
   - Other registers, such as `DEVICE_SHARED_IDLE_DURATION_CFG` or `GLOBAL_PKG_C_S_CONTROL_REGISTER`, may specify shared or dedicated idle timings, impacting the timer/event behavior across firmware components.

---

## 5. Sequence Diagram

```mermaid
sequenceDiagram
    participant SW as Software
    participant HW as Hardware
    participant Timer as Timer
    SW->>HW: Write to IO_CRYCLK_TIMER_COMMAND (Set Timeout)
    HW->>Timer: Enable Timer (Post Timer Action)
    Note over HW,Timer: Timer is active
    Timer-->>Timer: Timeout occurs
    Timer->>HW: Timer Expired Interrupt
    HW->>SW: Notify Timer Expiry (Interrupt Event)
    SW->>HW: Use start_pmsync_handshake.signal_raise()
    HW->>HW: Notify State Change (Start Handshake)
    Note right of HW: Wait for hwrs_pmsync_handshake_done
    HW->>SW: Handshake Complete (State Confirmation)
```

---

## 6. Software Programming Guide

To use the **Timers and Events** feature, follow these steps:

**1. Initialization**:
   - Determine the required timer type and initialize the corresponding register. For example, for crystal clock timers, write the timeout value to `IO_CRYCLK_TIMER_COMMAND` and enable the timer.

**2. Enabling Events**:
   - Use the `start_pmsync_handshake.signal_raise()` method to raise event signals for state changes.
   - Implement handling for signals such as `hwrs_pmsync_handshake_done` to confirm the completion of events.

**3. Monitoring and Handling**:
   - Monitor the timer expiration notifications via interrupts and handle associated timeout events.
   - For example, upon timeout, trigger state machine transitions or inform the firmware about upcoming idle states.

**4. Cleanup**:
   - On system shutdown or feature disablement, cancel the active timers (e.g., via the `idle_timer.cancel_timer` function in `write_register`) and reset event signals via `start_pmsync_handshake.signal_lower()`.

---

## 7. Notes / Limitations

- **Simulation-Specific Behavior**: Some register features, such as `DFX_PROBE_MODE_COMMAND`, may not fully simulate their physical hardware counterparts in debug environments.
- **Unimplemented Stubs**: Not all registers contribute directly to timers/events in the current generation, necessitating validation against feature-specific documentation.
- **Custom Timing Sources**: The `xtal_tsc_counter.calc_timeout` method operates uniquely with firmware-driven setups. Ensure alignment with firmware calibration parameters.

--- 

This overview provides a deep functional explanation of **Timers and Events**, aimed at both hardware engineers addressing feature integration and software developers interacting with the hardware.