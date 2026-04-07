# Event Handlers

## Overview

Event handlers in the simulation environment serve as the backbone for modeling time-triggered or Simics-event-triggered mechanisms. Events represent behaviors such as DMA completions, timer expirations, or interrupt posting, ensuring the design faithfully models expected hardware-software interactions. Events rely on an event queue to chronologically organize and simulate their functional behavior as defined in the timing model.

Within this system, event handlers are implemented using the **Device Modeling Language (DML)**, which allows developers to specify both their trigger conditions and subsequent actions. In the context of this documentation, events are tailored to model state machine transitions, timer resets, telemetry data pulls, and other firmware-level functionalities.

---

## Event Summary Table

| Event Name               | Trigger Condition                            | Actions                                                                                   |
|--------------------------|----------------------------------------------|------------------------------------------------------------------------------------------|
| `_fsm_event`             | Delayed state machine event                  | No direct actions, models state transitions                                              |
| `reset_entry_timer`      | Timer expiration or manual arm enablement    | Updates the reset state entry status, optionally re-arming the timer                     |
| `therm_telem_puller`     | Periodic execution or manual start           | Pulls thermal telemetry data; optionally re-arms itself based on conditions              |
| `tsc100_timer`           | Timer expiration                             | Updates GPSB registers; uninstalls microcontroller stall                                 |

---

## Per-Event Details

### Event `_fsm_event`

- **Purpose**: 
  Represents delayed state machine events. Used heavily for modeling finite state machine transitions triggered by time or another Simics event.
  
- **Trigger Mechanism**: 
  Derived from `_fsm_delayed_event`. Activated internally or via a simulation trigger.

- **What the `event()` Method Does**: 
  No `event()` method is implemented for this event. Actions occur indirectly through state machine progression modeled by the simulation.

- **Registers Updated**: 
  None directly.

- **Interrupts Raised**: 
  None.

- **Downstream Effects**: 
  Propagates state machine execution further in the design.

---

### Event `reset_entry_timer`

- **Purpose**: 
  Manages and coordinates timed reset sequences. Ensures accurate timing of firmware-like reset handling.

- **Trigger Mechanism**: 
  Timer expiration or manual invocation of `arm()`.

- **What the `event()` Method Does**:
  Logs the expiration of the timer, updates the reset entry status to the next state, and optionally re-arms the timer.

- **Registers Updated**:
  None directly.

- **Interrupts Raised**:
  None directly.

- **Downstream Effects**:
  Advances the hardware reset flow based on the timer event.

---

### Event `therm_telem_puller`

- **Purpose**: 
  Handles thermal telemetry data gathering processes, providing periodic telemetry pulling unless disabled.

- **Trigger Mechanism**: 
  Invoked periodically or through an initial manual start via the `arm()` method.

- **What the `event()` Method Does**:
  - Pulls thermal data using `pulling_dts_data()`.
  - Checks if pulling has been stopped (`therm_telem_pulling_stopped()`).
  - Re-arms itself with the period specified (`therm_telem_pulling_period_in_us.val`) if appropriate.

- **Registers Updated**:
  None directly.

- **Interrupts Raised**:
  None directly.

- **Downstream Effects**:
  Sustains and updates the hardware telemetry system to reflect real-time thermal characteristics.

---

### Event `tsc100_timer`

- **Purpose**: 
  Manages timed operations for TSC100, setting registers and synchronizing actions.

- **Trigger Mechanism**: 
  Timer expiration or manual invocation of the `arm()` function.

- **What the `event()` Method Does**:
  - Sets `SCU_GPSB_CR.TSC100_TIMER.Run_Busy` to `0`, clearing the timer's busy status.
  - Sets `SCU_GPSB_CR.FASTPATH_GLOBAL.Tsc100_Timer` to `1`, indicating the timer completed.
  - Calls `unstall_uC()` to resume operations on the stalled microcontroller.

- **Registers Updated**:
  - `SCU_GPSB_CR.TSC100_TIMER.Run_Busy`.
  - `SCU_GPSB_CR.FASTPATH_GLOBAL.Tsc100_Timer`.

- **Interrupts Raised**:
  None.

- **Downstream Effects**:
  Ensures synchronization of TSC100 timer actions as part of GPSB operation.

---

## Event Timing Diagram

### `reset_entry_timer` Process Flow

```mermaid
sequenceDiagram
    participant Firmware as Firmware/SW
    participant Timer as Reset_Entry_Timer
    participant ResetFSM as Reset_State_Machine
    Firmware->>Timer: `arm(when, timer_id)`
    Timer->>Timer: Expire after `when`
    Timer->>Firmware: Log timer expiration
    Timer->>ResetFSM: Update entry status, post state
    ResetFSM->>Firmware: Progress reset flow
```

### `therm_telem_puller` Process Flow

```mermaid
sequenceDiagram
    participant Timer as Therm_Telem_Puller
    participant Telemetry as HW Telemetry Module
    Timer->>Telemetry: `pulling_dts_data()`
    Timer->>Timer: Check `therm_telem_pulling_stopped()`
    alt Pulling not stopped
        Timer->>Timer: Re-arm with `therm_telem_pulling_period_in_us.val`
    else Pulling stopped
        Timer->>Telemetry: Log stop
    end
```