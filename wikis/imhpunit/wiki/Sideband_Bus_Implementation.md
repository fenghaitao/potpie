# Sideband Bus Implementation

## Overview

This device implements sideband configuration bus interfaces for facilitating configuration and power management tasks. The device connects to two types of sideband buses:

1. **GPSB (General Purpose Sideband Bus)**:
   - Role: Handles generic configuration transactions for the device.
   - Interface: Receives incoming transactions via the `gpsb` PORT.
2. **PMSB (Power Management Sideband Bus)**:
   - Role: Manages power-management-specific transactions.
   - Interfaces:
     - Receives incoming transactions via the `pmsb` PORT.
     - Initiates outgoing transactions via the `pmsb_router` CONNECT.

### Purpose of Each Sideband Interface
- The GPSB interface (`gpsb`) manages general configuration and memory-mapped access for internal registers.
- The PMSB interface (`pmsb` PORT) facilitates power-related features like power state transitions, temperature sensing, and other power granularity settings.
- The PMSB CONNECT (`pmsb_router`) initiates power-management-related transactions targeting external components.

## Sideband Interface Summary Table

| Interface Name  | Bus Type | Direction | Role       | Implemented Interface       |
|------------------|----------|-----------|------------|-----------------------------|
| `gpsb`          | GPSB     | IN        | Target     | General purpose configuration |
| `pmsb`          | PMSB     | IN        | Target     | Power management transactions |
| `pmsb_router`   | PMSB     | OUT       | Initiator  | Sends power-management messages |

## Supported Opcode / Message Catalogue

### [GPSB] PORT `gpsb`

| Opcode Value | Opcode Name/Symbol   | Handler Method         | Description of Action                                  |
|--------------|-----------------------|------------------------|-------------------------------------------------------|
| `0x00`       | `SB_OP_MRd`          | `nonposted`            | Handles memory read requests.                        |
| `0x01`       | `SB_OP_MWr`          | `nonposted`            | Handles memory write requests.                       |
| `0x02`       | `SB_OP_IORd`         | `nonposted`            | Handles IO read requests.                            |
| `0x03`       | `SB_OP_IOWr`         | `nonposted`            | Handles IO write requests.                           |
| `0x04`       | `SB_OP_CfgRd`        | `nonposted`            | Reads a configuration register.                     |
| `0x05`       | `SB_OP_CfgWr`        | `nonposted`            | Writes to a configuration register.                 |
| `0x06`       | `SB_OP_CRRd`         | `nonposted`            | Reads a CR address space.                           |
| `0x07`       | `SB_OP_CRWr`         | `nonposted`            | Writes to a CR address space.                       |

### [PMSB] PORT `pmsb`

| Opcode Value | Opcode Name/Symbol   | Handler Method         | Description of Action                                  |
|--------------|-----------------------|------------------------|-------------------------------------------------------|
| `0x00`       | `SB_OP_MRd`          | `nonposted`            | Handles memory reads targeting power-management areas. |
| `0x01`       | `SB_OP_MWr`          | `nonposted`            | Handles memory writes for power-related operations.    |
| `0x02`       | `SB_OP_IORd`         | `nonposted`            | Handles IO-specific reads for power tasks.            |
| `0x03`       | `SB_OP_IOWr`         | `nonposted`            | Sends IO-specific write commands related to power.    |
| `0x04`       | `SB_OP_CfgRd`        | `nonposted`            | Reads configuration registers related to power.       |
| `0x05`       | `SB_OP_CfgWr`        | `nonposted`            | Writes to configuration registers related to power.   |

### [PMSB] CONNECT `pmsb_router`

| Opcode Value | Opcode Name/Symbol | Handler Method   | Description of Action                                  |
|--------------|---------------------|------------------|-------------------------------------------------------|
| `N/A`        | `DEST_REMAP`       | `dest_id_remap`  | Remaps destination IDs for power-message routing.     |

## Per-Interface Workflow Details

### [GPSB] PORT `gpsb`

**Hardware Feature:** General configuration transactions.  

#### Workflow Sequence:
1. Sender issues a `SB_OP_MRd` opcode with payload for a memory read request.
2. The device router validates the destination ID and accesses the defined register.
3. The response is prepared and sent back to the sender with the requested data.

#### Mermaid Sequence Diagram:
```mermaid
sequenceDiagram
    participant Sender
    participant Device
    Sender->>Device: SB_OP_MRd opcode (address, length)
    Device->>Device: Validate register access
    Device->>Sender: Data payload in response
```

**Registers Affected:** Addressed configuration registers (`gpsb`).

---

### [PMSB] PORT `pmsb`

**Hardware Feature:** Power management register reads/writes.

#### Workflow Sequence:
1. Sender sends `SB_OP_CfgWr` opcode to write to a power-state register.
2. The device decodes the address and writes the new value.
3. If applicable, a status report or interrupt is issued as a result.

#### Mermaid Sequence Diagram:
```mermaid
sequenceDiagram
    participant Sender
    participant Device
    Sender->>Device: SB_OP_CfgWr (FID, BAR, Offset, Data)
    Device->>Device: Write data to PMSB register
    Device->>Sender: Completion acknowledgment
```

**Registers Affected:** Power-state configuration registers, general `pmsb` registers.

---

### [PMSB] CONNECT `pmsb_router`

**Hardware Feature:** Initiates power-state transition requests.

#### Workflow Sequence:
1. The `pmsb_router` initiates a `DEST_REMAP` action for targeting a new destination via the `dest_id_remap` method.
2. The hardware processes the remapped message and forwards it.

#### Mermaid Sequence Diagram:
```mermaid
sequenceDiagram
    participant Device
    participant Router
    Device->>Router: DEST_REMAP with destination ID
    Router->>Router: Execute remapping logic
    Router->>Device: Confirm remapped address
```

**Registers Affected:** `IO_PM_IOSFSB_HEADER_0`, `IO_PM_IOSFSB_PAYLOAD`.

## Feature → Opcode Mapping

| Hardware Feature              | Related Opcode(s)         | Description                                   |
|-------------------------------|---------------------------|-----------------------------------------------|
| General Register Access       | `SB_OP_CfgRd`, `SB_OP_CfgWr` | Reads/writes to key configuration registers. |
| Power State Transitions       | `SB_OP_MRd`, `SB_OP_MWr`     | Reads/writes for power-state transitions.     |
| IO Reads/Writes               | `SB_OP_IORd`, `SB_OP_IOWr`   | Handles IO-specific operations.               |

## Error Handling

- **Unsupported Opcodes:** Logged as "spec_viol" with details. Transactions are ignored unless specific workarounds apply.
- **Malformed Transactions:** The device halts processing of invalid transactions and logs the issue. Supported responses are omitted to prevent further side effects.
- **Misaligned Addresses:** Transactions with incorrect alignment are dropped. Diagnostic logs help identify the root cause.

## Usage Notes

- **Ordering Constraints:** GPSB and PMSB transactions must adhere to their non-posted/posted execution constraints. Non-posted operations are required to complete before subsequent operations are issued.
- **Concurrency Management:** Simultaneous access to sideband resources must ensure mutual exclusion to avoid race conditions in shared registers.
- **Retry Behavior:** Malformed transactions must not be retried without correction; improper retries can result in undefined device behavior.