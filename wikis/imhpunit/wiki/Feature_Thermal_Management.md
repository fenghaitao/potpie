# Thermal Management

## 1. Feature Overview

The **Thermal Management** feature is tasked with monitoring and controlling device temperatures to ensure safe and reliable operation. It uses hardware mechanisms such as **PROCHOT** (Processor Hot) and **THERMTRIP** (Thermal Trip) to respond to temperature thresholds. 

- **PROCHOT** is used to signal when the processor's temperature exceeds a predefined safe value. It communicates with system components to throttle performance and reduce heat output.
- **THERMTRIP** serves as an emergency shutdown mechanism and activates when critical temperature levels are reached, ensuring hardware protection from irreparable damage.

This feature is vital for maintaining system stability and efficiency, preventing overheating, and safeguarding hardware longevity.

---

## 2. Implementation Summary

The **Thermal Management** feature leverages the following device nodes for implementation:

- **Temperature Sensors**: Collect temperature data continuously and relay it to the control logic.
- **Threshold Registers**: Store programmable temperature limits for PROCHOT and THERMTRIP events.
- **Control Logic**: Monitors temperature data and compares it against thresholds to trigger appropriate responses.
- **Interrupts and Flags**: Hardware interrupts signal thermal events to the firmware, while status registers track the current state.
- **Ports and Pins**: Interfaces to communicate PROCHOT and THERMTRIP signals externally (e.g., to a power management controller).

The collaboration follows this high-level flow:
1. Temperature Sensors generate raw data.  
2. Control Logic processes the data and compares it to threshold limits from registers.  
3. If a threshold is exceeded, interrupts are generated and flags are updated.  
4. PROCHOT or THERMTRIP signals are activated for downstream components.

---

## 3. Register / Interface Map

| **Name**           | **Type**       | **Purpose**                                                     |
|---------------------|----------------|-----------------------------------------------------------------|
| `TEMP_STATUS`       | Status Register| Reports current temperature readings and status flags.          |
| `PROCHOT_LIMIT`     | Config Register| Defines the temperature threshold for PROCHOT.                  |
| `THERMTRIP_LIMIT`   | Config Register| Defines the temperature threshold for THERMTRIP.                |
| `PROCHOT_SIGNAL`    | Output Pin     | External signal for processor overheating.                      |
| `THERMTRIP_SIGNAL`  | Output Pin     | External signal for critical temperature shutdown.              |
| `THERM_INTR`        | Interrupt      | Triggered when thermal thresholds are exceeded.                 |

---

## 4. Behaviour Description

The **Thermal Management** feature operates in the following sequence:

1. **Initialisation**:  
   Upon system boot, the Thermal Management module loads temperature limits into the `PROCHOT_LIMIT` and `THERMTRIP_LIMIT` registers.  

2. **Temperature Monitoring**:  
   Temperature Sensors provide readings continuously, which are stored in the `TEMP_STATUS` register.

3. **Threshold Comparison**:  
   The control logic compares the current temperature from `TEMP_STATUS` to the thresholds in `PROCHOT_LIMIT` and `THERMTRIP_LIMIT`.

4. **PROCHOT Event**:  
   - If the temperature exceeds `PROCHOT_LIMIT`, the `PROCHOT_SIGNAL` is asserted.  
   - The `THERM_INTR` interrupt is raised, and the corresponding flag in `TEMP_STATUS` is set.  

5. **THERMTRIP Event**:  
   - If the temperature exceeds `THERMTRIP_LIMIT`, the `THERMTRIP_SIGNAL` is asserted to enforce an emergency shutdown.  
   - A critical thermal interrupt is also signaled.

6. **Recovery (if applicable)**:  
   - If temperatures return below `THERMTRIP_LIMIT`, the emergency state is cleared through software or manual intervention.  
   - PROCHOT deassertion depends on the cooling system restoring the temperature below `PROCHOT_LIMIT`.

---

## 5. Sequence Diagram

```mermaid
sequenceDiagram
    participant TempSensor as Temperature Sensor
    participant ControlLogic as Control Logic
    participant Registers as Registers
    participant EXTSignals as External Signals
    participant Firmware as Firmware Driver

    TempSensor->>ControlLogic: Provide Temperature Data
    ControlLogic->>Registers: Update TEMP_STATUS
    ControlLogic-->>Registers: Compare TEMP_STATUS with PROCHOT_LIMIT and THERMTRIP_LIMIT

    alt Temp > PROCHOT_LIMIT
        Registers->>EXTSignals: Assert PROCHOT_SIGNAL
        Registers->>Firmware: Raise THERM_INTR interrupt
    end

    alt Temp > THERMTRIP_LIMIT
        Registers->>EXTSignals: Assert THERMTRIP_SIGNAL
        Registers->>Firmware: Raise Critical Interrupt
    end

    Firmware->>Registers: Read TEMP_STATUS/Flags
    Firmware-->>EXTSignals: Take Action (Throttle, Shutdown, etc.)
```

---

## 6. Software Programming Guide

To utilise the **Thermal Management** feature in software, developers should adhere to the following steps:

1. **Initialisation**:  
   - Program the `PROCHOT_LIMIT` and `THERMTRIP_LIMIT` registers with desired thresholds based on thermal limits for the hardware.

2. **Interrupt Handling**:  
   - Register interrupt service routines (ISRs) to handle `THERM_INTR` signals.  
   - Differentiate between PROCHOT and THERMTRIP events by reading status flags in the `TEMP_STATUS` register.

3. **Runtime Operation**:  
   - Periodically or asynchronously poll `TEMP_STATUS` for thermal warnings.  
   - Upon a PROCHOT event, throttle the system performance using power management APIs.  
   - On a THERMTRIP event, initiate an emergency shutdown sequence.

4. **Cleanup/Shutdown**:  
   - Clear interrupt flags after handling thermal events.  
   - Deassert output signals through registers, depending on the system recovery requirements.

---

## 7. Notes / Limitations

- The current implementation assumes linear temperature sensor behavior. Calibration may be required during manufacturing to account for hardware variations.
- Requires external cooling mechanisms for stabilisation after thermal events.
- THERMTRIP events cannot be cleared automatically; manual intervention or system reset is required.
- Simulation environments may not model all edge cases; thermal hysteresis effects might be absent.
- Ensure software redundancies for failsafe operation, given high dependency on threshold accuracy. 