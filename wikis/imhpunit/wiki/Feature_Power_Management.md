# Hardware Feature: Power Management

## **Feature Overview**

The **Power Management** feature is a critical hardware capability designed to manage the power states and transitions of the system. Its role is to optimize energy efficiency without compromising performance, ensuring that the hardware operates at a minimal power level during idle or low-load conditions while quickly resuming full operation when required. This feature plays a central role in battery-powered devices, energy-conscious systems, and thermal management.

The feature utilizes programmable state machines to control the transitions between power states and provides hooks for software to configure and monitor these states dynamically. It ensures smooth coordination between hardware components as they enter or exit low-power modes.

---

## **Implementation Summary**

The **Power Management** feature is implemented through collaboration between multiple DML-defined nodes, including registers, events, and ports. The integration ensures tight coupling between software-programmable control points and low-level hardware actions.

- **Templates**: The feature relies on a state machine template for managing transitions.
- **Banks**: Power State Registers (PSR) are organized in a dedicated register bank for power configuration.
- **Registers**: Key registers include the Power Mode Register and Power State Command Register, among others.
- **Ports**: Communication ports are used for handshaking between subsystems when transitioning power states.
- **Events**: Low-power entry and wake-up events trigger or respond to external interrupts or internal timers.

---

## **Register / Interface Map**

| **Name**              | **Type**      | **Purpose**                                                                 |
|------------------------|---------------|-----------------------------------------------------------------------------|
| `POWER_MODE_REG`       | Configuration | Controls the current power mode (e.g., Active, Low Power, Sleep).           |
| `POWER_CMD_REG`        | Command       | Issues commands to request state transitions.                               |
| `WAKEUP_IRQ_STATUS`    | Status        | Registers the source of the wake-up event (e.g., timer, GPIO interrupt).    |
| `POWER_TIMER_REG`      | Timer         | Configures the power management timer for timed low-power transitions.      |
| `CORE_STATUS_REG`      | Status        | Monitors core readiness during power state transitions.                     |
| `HANDSHAKE_PORT`       | Communication | Synchronizes power state between hardware subsystems.                       |

---

## **Behaviour Description**

The **Power Management** feature operates as follows:

1. **Initialization**
   - The software configures the `POWER_MODE_REG` to specify the default power mode at boot-up.
   - The driver initializes wake sources by configuring the `WAKEUP_IRQ_STATUS` and `POWER_TIMER_REG`.

2. **Power State Transition**
   - When the system is idle, the driver writes to `POWER_CMD_REG` to request a lower power state.
   - The hardware state machine evaluates the request and verifies readiness using `CORE_STATUS_REG`.
   - Once verified, the state machine transitions to the requested power state, lowering clock speeds and powering down unused subsystems.
   - If handshaking is required, the state is synchronized using `HANDSHAKE_PORT`.

3. **Wake-up**
   - Upon receiving a wake-up event (e.g., IRQ, timer expiration), the hardware transitions to the Active state.
   - The wake-up reason is recorded in `WAKEUP_IRQ_STATUS`.
   - Core readiness is monitored via `CORE_STATUS_REG` for the active state, after which normal operations resume.

---

## **Sequence Diagram**

```mermaid
sequenceDiagram
    participant SW as Software
    participant HW as Hardware
    SW->>HW: Write POWER_CMD_REG (Low Power Request)
    HW-->>SW: Read CORE_STATUS_REG (Ready Check)
    HW->>HW: Transition to Low Power State
    Note right of HW: Reduce clocks, deactivate subsystems
    SW->>HW: Set POWER_TIMER_REG<br>to define wake-up interval
    HW->>HW: Internal timer starts
    HW-->>HW: Timer expires<br>(Wake-up Event)
    HW->>SW: Update WAKEUP_IRQ_STATUS<br>(Reason: Timer)
    HW->>SW: Signal State Ready<br>via CORE_STATUS_REG
    SW->>HW: Resume operations in active mode
```

---

## **Software Programming Guide**

Driver and firmware developers must perform the following steps to configure and use the **Power Management** feature:

1. **Initialization**
   - Program the `POWER_MODE_REG` with the initial power mode during boot.
   - Set up the wake-up sources, such as IRQs and timers, by writing to `WAKEUP_IRQ_STATUS` and `POWER_TIMER_REG`.

2. **Requesting Low Power State**
   - Evaluate system readiness for low power (e.g., check activity on critical peripherals).
   - Write the desired low-power mode to the `POWER_CMD_REG`.
   - Monitor the `CORE_STATUS_REG` to ensure the transition has completed successfully.

3. **Handling Wake-up**
   - Register an interrupt service routine (ISR) to handle wake-up events.
   - Read the `WAKEUP_IRQ_STATUS` register to determine the source of wake-up.
   - Re-enable subsystems and restore critical configurations upon resuming active mode.

4. **Error Handling**
   - Check `POWER_CMD_REG` for error codes if the transition request fails.
   - Retry conditional retries based on `CORE_STATUS_REG` feedback.

5. **Cleanup**
   - Reset the `POWER_MODE_REG` and clear wake-up status registers during system shutdown.

---

## **Notes / Limitations**

1. **Simulation-Specific Behaviors**
   - In simulation environments, low-level hardware events might not trigger the state transitions as in a real device.
   - The power timer function may be stubbed in the simulation environment.

2. **Unimplemented Stubs**
   - Some wake-up sources may not be fully modeled in the current hardware revision.

3. **Response Latency**
   - Transition latency between power states varies based on system load and hardware configuration. Developers must account for this latency in time-sensitive applications.

4. **External Dependencies**
   - Proper functioning of this feature depends on other power-domain control hardware being fully initialized and configured. Ensure proper initialization order in system firmware.