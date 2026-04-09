# Event Handlers

## Overview

Event handlers in a hardware-software co-design simulation serve as mechanisms to model time-triggered or simulation-triggered behaviors. These scenarios include completing Direct Memory Access (DMA) operations, posting interrupts, expiring timers, adjusting power states, and more. 

In a Simics-based simulation, events are central to achieving accurate timing and behavior modeling. They are processed through an event queue, ensuring appropriate sequencing of operations. Each event is defined by its trigger condition (e.g., a hardware signal, timer expiration, or software write) and its associated set of actions. These actions may involve updating hardware registers, triggering downstream events, or managing memory.

This document outlines the various events in the system, their triggers, and the actions they perform. Details such as source files, methods, and diagrams are provided for clarity.

---

## Event Summary Table

| **Event Name**                | **Trigger Condition**                      | **Actions**                                                                                  |
|-------------------------------|--------------------------------------------|---------------------------------------------------------------------------------------------|
| `hpm_fsm`                    | A push to the HPM buffer                   | Handles HPM messages, releases memory, re-posts with latency                                |
| `idle_timer`                 | Timer expiration                           | Logs expiration, updates Timer Masks, potentially invokes watchdog processing              |
| `local_filter_timer`         | State change in idle/wake detection        | Posts or cancels the timer, logs state changes, updates wake status                        |
| `ps_timer`                   | Waiting for power state acknowledgment     | Logs PS timer expiry, resets operation state mask, dispatches follow-up processing         |
| `pmax_pwm_throttle_trigger`  | Throttle cycle accumulation or PWM set     | Updates cycle count, triggers fastpath adjustment upon threshold, reposts with next trigger|

---

## Per-Event Details

### **EVENT `hpm_fsm`**
- **Purpose**: This event is responsible for handling HPM (Hierarchy Process Model) messages when data is pushed to the `hpm_buffers`.
- **Trigger Mechanism**: Triggered when new data is pushed into the HPM buffer via the `push()` method.
- **`event()` Method Details**:
  - Checks if the HPM buffer is empty; if so, it returns.
  - Processes the first HPM message in the queue by invoking the `handle_hpm_message()` function.
  - Frees memory allocated for handled data.
  - Posts a new event with added latency for further handling.
- **Updated Registers**: Not explicitly updated, handles abstract buffer processing.
- **Downstream Effects**: Drives HPM-based processing logic.

---

### **EVENT `idle_timer`**
- **Purpose**: Manages expiration of idle and cryclk timers and updates Timer Masks.
- **Trigger Mechanism**: Triggered when a system or cryclk timer expires.
- **`event()` Method Details**:
  - Validates the incoming timer ID. If invalid, triggers an assertion.
  - Distinguishes between fastclk and cryclk timers, processing them differently.
  - Logs timer expiration and updates respective Timer Masks registers.
  - Invokes `watchdog_timer_expired()` for specific cryclk timer IDs.
- **Updated Registers**:
  - `IO_FASTPATH_TIMERS.Timers_MaskX`
  - `IO_FASTPATH_TIMERS.Cryclk_Timers_MaskX`
- **Interrupts**: Watchdog interrupt may be triggered.
- **Downstream Effects**:
  - Decision-making for performance and system state.

---

### **EVENT `local_filter_timer`**
- **Purpose**: Handles local idle and wake timer posting, expiration, and updates based on the hardware's idle or wake status.
- **Trigger Mechanism**: Activated by idle or wake transition events.
- **`event()` Method Details**:
  - Logs the expiration of the idle filter timer.
  - Updates the hardware wake status.
- **Other Methods**:
  - `on_idle()`: Posts a timer with duration derived from the hardware's hysteresis value and clock frequency.
  - `on_wake()`: Removes existing timer posts and updates wake state.
- **Updated Registers**:
  - `IO_IDLE_HW_WAKE_STATUS`
- **Downstream Effects**:
  - Determines the system's ability to transition into or out of idle states.

---

### **EVENT `ps_timer`**
- **Purpose**: Tracks the expiry of power state requests that are waiting for acknowledgment.
- **Trigger Mechanism**: Triggered manually or by state-machine transition into the acknowledgment-wait state.
- **`event()` Method Details**:
  - Checks operational masks to validate ongoing PS operation.
  - Logs appropriate messages depending on event trigger validity.
  - Resets state-related operational masks.
  - Invokes dispatcher processing upon completion.
- **Updated Registers**:
  - Manages internal operation state (`state.val`).
- **Downstream Effects**:
  - Ensures coordinated acknowledgment of power transitions.

---

### **EVENT `pmax_pwm_throttle_trigger`**
- **Purpose**: Handles throttling logic for PMAX operations when processing cycles accumulate or PWM conditions are met.
- **Trigger Mechanism**: Triggered when accumulated cycles exceed thresholds or PWM enable states are detected.
- **`event()` Method Details**:
  - Incrementally updates the value of `IO_ACCUMULATED_THROTTLE_CYCLES`.
  - Validates against the throttle threshold.
  - Adjusts fastpath thresholds dynamically.
  - Re-posts for subsequent throttle checks.
- **Updated Registers**:
  - `IO_ACCUMULATED_THROTTLE_CYCLES.Accum_Throttle_Cycles`
  - `IO_FASTPATH_THERMAL.Throttle_Threshold_Event`
- **Downstream Effects**:
  - Dynamic management of PMAX system throttling based on operational cycles.

---

## Event Timing Diagram

### Sequence for `idle_timer` Event Flow
```mermaid
sequenceDiagram
    participant Fclk_Timer as Fastclk Timer
    participant Cryclk_Timer as Cryclk Timer
    participant Watchdog as Watchdog Timer
    participant System as System Log
    participant Register as Timer Masks Register

    Fclk_Timer->>+System: Timer expired log (Fastclk)
    Fclk_Timer->>+Register: Update Timer MaskX
    Cryclk_Timer->>+System: Timer expired log (Cryclk)
    Cryclk_Timer->>+Register: Update Cryclk Masks
    Cryclk_Timer->>+Watchdog: Trigger watchdog_timer_expired
    System->>-Fclk_Timer: Acknowledge logs
    Register->>-Cryclk_Timer: Timer updates complete
```

This diagram visualizes how the `idle_timer` operates when its associated timers expire and trigger updates to hardware registers or processing of watchdog timers. Output logging occurs at various steps to trace the event flow.