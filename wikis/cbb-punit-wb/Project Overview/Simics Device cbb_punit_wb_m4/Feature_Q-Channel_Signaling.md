# Q-Channel Signaling Feature

## 1. Feature Overview

**Q-Channel Signaling** provides hardware-ready signaling using a Q-Channel interface. It plays a crucial role in system-level power management by controlling transitions between power states. This feature ensures robust communication between hardware subsystems using dedicated Q-Channel protocol signals like QREQ, QACCEPT, QDENY, and QACTIVE.

These signals coordinate when a requesting device can enter or exit a low-power state. By managing hardware-ready signals along with acknowledgments and denies, the Q-Channel logic helps maintain system integrity during dynamic power state changes.

---

## 2. Implementation Summary

The implementation of Q-Channel signaling spans multiple **DML nodes**, including templates, registers, banks, and connectivity interfaces:

1. **Templates**:
   - `t_qchannel_device`: Implements the QREQ transition logic and defines functions (`send_qacceptn_to_pmu`, `send_qdeny_to_pmu`) to signal acceptance or denial.
   - `t_qchannel_logic`: Handles state transitions for QREQ, QACCEPT, QDENY, and QACTIVE, implementing the logic for pin changes and interfacing with the parent state machine (`state`).
   - `t_qchannel_port`: Manages hardware-level connectivity and Q-Channel readiness status (`qchannel_connected`).

2. **Banks**:
   - `scu_gpsb_cr` provides control registers for Q-Channel components, such as the policy, response, and status registers (`CBB_Q_CHANNEL_POLICY`, `CBB_Q_CHANNEL_RSP`, and `CBB_Q_CHANNEL_STATUS`).

3. **Registers**:
   - **`CBB_Q_CHANNEL_POLICY`**: Configures Q-Channel policies like override enable flags for `qacceptn` and `qdeny`.
   - **`CBB_Q_CHANNEL_RSP`**: Captures responses from the Q-Channel status logic, including control overrides and acceptance/denial evaluation.
   - **`CBB_Q_CHANNEL_STATUS`**: Reflects the current Q-Channel FSM state and signal levels (`Q_Active`, `Q_Accept`, `Q_Deny`, `Q_Req`).

4. **State Machine**:
   Defined within **`p_channel_fsm`**. Detects and reacts to state transitions such as `Q_REQUEST`, `Q_DENIED`, and `Q_RUN`.

5. **Connectivity**:
   - `qchannel` interface links requesting devices to the power management unit (PMU).
   - Signals (`change_pin`, `qchannel_connected`) ensure proper runtime binding.

---

## 3. Register / Interface Map

| Name                         | Type           | Purpose                                                                                     |
|------------------------------|----------------|---------------------------------------------------------------------------------------------|
| `CBB_Q_CHANNEL_POLICY`       | Register       | Configures the policy for Q-Channel logic, including enable flags for control overrides.    |
| `CBB_Q_CHANNEL_RSP`          | Register       | Facilitates signal exchanges, such as acceptance/denial evaluation.                        |
| `CBB_Q_CHANNEL_STATUS`       | Register       | Provides the current FSM state (e.g., `Q_RUN`, `Q_REQUEST`) and Q-signal statuses.          |
| `qchannel`                   | Interface      | Connects devices implementing Q-Channel to the PMU.                                        |
| `t_qchannel_device`          | Template       | Encapsulates Q-Channel device logic for handling signal transitions (e.g., QREQN, QACCEPTN).|
| `t_qchannel_logic`           | Template       | Implements Q-signal state transitions like accept, deny, and state queries.                |
| `t_qchannel_port`            | Template       | Manages the connectivity interface, ensuring hardware readiness.                           |
| `p_channel_fsm`              | Bank           | Manages the state machine for Q-Channel signaling logic flow.                              |

---

## 4. Behaviour Description

The Q-Channel implementation works as follows:

1. **Device Requests**:
   - A device asserts the **QREQN** signal (`true`) using `t_qchannel_device`.
   - `t_qchannel_logic` changes the pin state and propagates **QREQN** to the Q-channel PMU interface via `send_qacceptn_to_pmu`.

2. **PMU Response**:
   - The state transitions (`Q_DENIED`, `Q_ACCEPTED`) are evaluated within the `p_channel_fsm`.
   - Acceptance (`qacceptn`) or denial (`qdeny`) signals are signaled back to the requesting device.

3. **Runtime FSM Updates**:
   - Registers like `CBB_Q_CHANNEL_STATUS` are dynamically updated to reflect FSM states (`Q_RUN`, `Q_CONTINUE`). For example:
      - `Fsm_State` determines the current mode.
      - `Q_Accept`, `Q_Deny`, etc., reflect the state of individual signals.

4. **Policies and Overrides**:
   - Overrides defined in `CBB_Q_CHANNEL_POLICY` (e.g., `QAccept_Ovrd_En`) are enforced by `CBB_Q_CHANNEL_RSP`.

5. **FSM End States**:
   - External signals, such as interrupts or power management events, trigger exit states from `Q_REQUEST` to `Q_RUN`, or `Q_DENIED`.

---

## 5. Sequence Diagram

```mermaid
sequenceDiagram
    actor Device
    participant `t_qchannel_device` as Q-Channel Device
    participant `t_qchannel_logic` as Q-Channel Logic
    participant FSM as Q-Channel FSM (PMU)

    Device->>`t_qchannel_device`: Assert QREQN
    `t_qchannel_device`->>`t_qchannel_logic`: Call change_pin for QREQN
    `t_qchannel_logic`->>FSM: Activate state Q_REQUEST
    
    FSM-->>`t_qchannel_logic`: Signal QDENY or QACCEPT
    `t_qchannel_logic`-->>`t_qchannel_device`: Reflect QACCEPTN/QDENY to device
    
    `t_qchannel_device`->>`t_qchannel_logic`: Transition to Q_RUN state
    FSM-->>`t_qchannel_logic`: Report Q_RUN state via registers
```

---

## 6. Software Programming Guide

### Initialization:
1. **Initialize Q-Channel Logic**:
   - Ensure proper bindings between Q-channel interfaces using `qchannel_connected`.

2. **Configure Policies**:
   - Set relevant `CBB_Q_CHANNEL_POLICY` fields for accept/deny policy overrides if required by firmware.

### Runtime:
1. **Signal Requests**:
   - Devices should toggle the QREQ signal using `qreqn` methods in `t_qchannel_device`.

2. **Monitor PMU Signals**:
   - Poll `CBB_Q_CHANNEL_STATUS` for the current FSM state and corresponding acknowledgment flags.

3. **Handle Denials**:
   - If denied, retry requests based on system-specific timeouts or policies.

### Cleanup:
- Disable Q-channel overrides in `CBB_Q_CHANNEL_POLICY` if applicable during shutdown.

---

## 7. Notes / Limitations

- **Simulation-Specific**: In certain platforms, not all FSM states (e.g., `Q_CONTINUE`) may be fully modeled.
- **Unimplemented Features**: Some state transitions (e.g., external interrupts) might require external scripting in simulation environments.
- **Debug Logging**: Enabling high verbosity for `log` levels within registers is recommended for in-depth debugging.

