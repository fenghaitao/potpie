# Sideband Bus Implementation

## Overview

This device interfaces with two sideband bus types:

1. **GPSB** (General Purpose Sideband Bus):  
   - Purpose: Handles generic configuration transactions.
   - Role: Target/Responder.  
   - Interfaces: Implements transaction access to internal configuration registers and peripheral devices via the `gpsb` PORT.

2. **PMSB** (Power Management Sideband Bus):  
   - Purpose: Manages power-related transactions, such as system state transitions and performance adjust requests.
   - Role: Target/Responder and Initiator.  
   - Interfaces: Includes both the `pmsb` PORT for receiving incoming transactions and the `pmsb_router` CONNECT node for initiating transactions upstream.  

The device uses these sideband interfaces for critical system operations such as register access, power management signaling, and configuration propagation over interconnects.

---

## Sideband Interface Summary Table

| Interface Name   | Bus Type | Direction | Role       | Implemented Interface                                     |
|------------------|----------|-----------|------------|----------------------------------------------------------|
| `gpsb`           | GPSB     | IN        | Target     | `iosf_sb_downstream_functions`, `iosf_cr_reg_access`, `iosf_sb_receive_register_access`, `iosf_sb_receive_register_access_txn_t`, `iosf_sb_receive_register_access_io_memory`, `iosf_sb_receive_register_access_generic` |
| `pmsb`           | PMSB     | IN        | Target     | `iosf_sb_downstream_functions`, `iosf_cr_reg_access`, `iosf_sb_receive_register_access`, `iosf_sb_receive_register_access_txn_t`, `iosf_sb_receive_register_access_io_memory`, `iosf_sb_receive_register_access_generic` |
| `pmsb_router`    | PMSB     | OUT       | Initiator  | `iosf_sb_send_register_access`, `iosf_sb_upstream_functions`, `iosf_sb_send_simple_message`, `iosf_sb_router_connect` |

---

## Supported Opcode / Message Catalogue

### GPSB (`gpsb` PORT)

| Opcode Value | Opcode Name/Symbol           | Handler Method       | Description of Action                                   |
|--------------|------------------------------|----------------------|--------------------------------------------------------|
| `0x01`       | `SB_OP_DEV_ARB_GNT`         | `posted`            | Handles device arbitration grant messages.            |
| `0x02`       | `SB_OP_GET_PATCH`           | `posted`            | Requests a firmware patch.                            |
| `0x03`       | `SB_OP_PATCH_CONTENT`       | `posted`            | Transfers firmware patch content.                     |
| `0x04`       | `SB_OP_PATCH_LOAD_ACK`      | `posted`            | Acknowledges firmware patch load.                     |
| `0x10`       | `SB_OP_SYNC`                | `posted`            | Synchronizes internal state with incoming messages.   |

### PMSB (`pmsb` PORT)

| Opcode Value | Opcode Name/Symbol           | Handler Method       | Description of Action                                   |
|--------------|------------------------------|----------------------|--------------------------------------------------------|
| `0x20`       | `SB_OP_PM2IP`               | `posted`            | Handles power management to IP-level commands.        |
| `0x21`       | `SB_OP_IP_READY`            | `posted`            | Indicates that the IP is ready for operation.         |
| `0x22`       | `PMSB_OP_ACK_PHASE`         | `posted`            | Acknowledges a specific phase in power sequencing.    |

### PMSB (`pmsb_router` CONNECT)

| Opcode Value | Opcode Name/Symbol           | Handler Method       | Description of Action                                   |
|--------------|------------------------------|----------------------|--------------------------------------------------------|
| (Custom)     | `SEND_REGISTER_ACCESS`       | `send`              | Initiates read/write access to system management registers. |

---

## Per-Interface Workflow Details

### GPSB PORT: `gpsb`
**Hardware Feature:** General configuration access.  
**Workflow Sequence:**  
- Sender issues an opcode (e.g., `SB_OP_SYNC`) -> device logs the message, validates the sender, and performs target operations -> sends completion response (if required).  

**Mermaid Diagram:**

```mermaid
sequenceDiagram
    sender->>+gpsb: SB_OP_SYNC
    gpsb->>gpsb: Validate target and process message
    gpsb->>-sender: Completion Response
```

**Registers Accessed:**  
- TPMI mailbox registers.  
- Configuration BAR (Base Address Register).  

---

### PMSB PORT: `pmsb`
**Hardware Feature:** Power and performance management coordination.  
**Workflow Sequence:**  
- Sender issues opcode (e.g., `SB_OP_PM2IP`) → the device decodes power-management requests → adjusts internal state and sends confirmation (if applicable).  

**Mermaid Diagram:**

```mermaid
sequenceDiagram
    sender->>+pmsb: SB_OP_PM2IP
    pmsb->>pmsb: Adjust performance state
    pmsb->>-sender: Acknowledge completion
```

**Registers Accessed:**  
- PMSB headers.  

---

### PMSB CONNECT: `pmsb_router`
**Hardware Feature:** Outgoing power interface messaging.  
**Workflow Sequence:**  
- Device generates a power-interface message → `pmsb_router` forwards the message upstream → waits for acknowledgment (if expected).  

**Mermaid Diagram:**

```mermaid
sequenceDiagram
    pmsb_router->>+upstream: Power state change message
    upstream->>-pmsb_router: Acknowledgment received
```

---

## Feature → Opcode Mapping

| Hardware Feature              | Opcode(s)              |
|-------------------------------|------------------------|
| Firmware Patch Management     | `SB_OP_GET_PATCH`, `SB_OP_PATCH_CONTENT`, `SB_OP_PATCH_LOAD_ACK` |
| Synchronization               | `SB_OP_SYNC`          |
| Device Arbitration            | `SB_OP_DEV_ARB_GNT`   |
| Performance Adjustments       | `SB_OP_PM2IP`         |
| Power State Readiness         | `SB_OP_IP_READY`      |

---

## Error Handling

**Unsupported Opcodes:**  
- The device logs the violation with `log spec_viol` and throws an exception.

**Malformed Transactions:**  
- Incoming data is validated for compliance with expected formats.  
- Misaligned or out-of-range accesses result in logged errors and ignored transactions.  

**Concurrency Handling:**  
- Each port ensures thread-safe operations by maintaining local copies of state variables.

---

## Usage Notes

- **Transaction Ordering:** For shared buses, transaction ordering is critical. The device ensures execution in opcode priority when receiving simultaneous messages.  
- **Concurrency:** Both GPSB and PMSB interfaces support concurrent operations. However, shared resources (e.g., internal registers) are protected against race conditions.  
- **Retry Mechanism:** If an operation fails (e.g., unsupported opcode), the sender is expected to retry with corrected input.  

This detailed documentation provides a complete reference to the sideband bus implementation, aiding hardware-software co-design workflows.