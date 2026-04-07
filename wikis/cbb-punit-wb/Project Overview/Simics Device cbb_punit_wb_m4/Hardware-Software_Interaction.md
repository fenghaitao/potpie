# Hardware-Software Interaction Workflows

## Overview

The `cbb_punit_wb_m4` device operates as a controller facilitating interactions between hardware components and higher-level software. It uses **MMIO (Memory-Mapped I/O)** for register access, with software accessing device registers to configure, control, or monitor functionality.

### Interaction Model:
1. **Read/Write Registers**: All operations center around register reads/writes. Software alters the device's behavior by writing to control registers or queries its state by reading status registers.
2. **Method Callbacks**: Specific registers trigger internal device methods or state transitions upon access, resulting in both software-observable side effects and changes in the hardware's internal state.
3. **Interrupts/Events**: Registers often queue interrupts or events, which are subsequently handled in software.
4. **Sideband Messages**: Some registers configure settings that trigger sideband communications or actions in downstream hardware components.
   
The device registers are **active**, meaning their reads/writes invoke callback logic written in DML (Device Modeling Language) that implements the side effects.

---

## Register Side-Effect Catalogue

For each **active register**, detailed information pertinent to firmware/driver development is outlined below in this format:
- Trigger: The operation software performs (read, write).
- Side Effect: Internal state changes, signals triggered, or actions taken by the hardware.
- Observable: Fields, interrupts, or other indications that confirm the operation was successful.

### Register: `core_pma_cr_command4`  
**Trigger**: SW WRITES `core_pma_cr_command4`  
**Side Effect**: Triggers a method (`send`) depending on the `over_pmsb` flag.  
- If `over_pmsb` is true: 
  - Executes the `core_pma_cr_write_pmsb`, which sends the register value to the peripheral.
- If false:
  - Executes `core_pma_cr_write_gpsb`.  
**Observable**: Value of `core_pma_cr_command4` reflects the written result. Downstream hardware behavior (e.g., mailbox transactions) verifies success.  

### Register: `u2c_direct_events`
**Trigger**: SW WRITES `u2c_direct_events`.  
**Side Effect**: Triggers the `send` method:
- Routes the signal to `core_pma_cr_write_gpsb`, passing the modified values downstream.  
**Observable**: Downstream registers monitor `u2c` events. Specific fields (`Preq`, `Pmi`, etc.) assert/deassert as hardware acknowledges requests.  

**Mermaid Sequence Diagram**:  
```mermaid
sequenceDiagram
    participant SW as Software
    participant REG as `u2c_direct_events`
    participant HW as Downstream HW
    SW->>REG: Write `P2u` field (e.g., set to 1)
    REG->>HW: Invoke `send()`, propagate event
    HW->>SW: Update status register or signal queue
```  

---

### Register: `RESET_START_STATUS`
**Trigger**: SW READS/WRITES `RESET_START_STATUS`  
**Side Effect (Write)**: Updates the corresponding `scu_gpsb_cr.PCODE_RESET_GENERIC[1]`.  
**Observable**: Reads return data from the same internal state (`PCODE_RESET_GENERIC[1]`).  

### Register: `RESET_START_STOP_CONTROL`
**Trigger**: SW READS/WRITES `RESET_START_STOP_CONTROL`  
**Side Effect**: Similar to `RESET_START_STATUS`, updates `scu_gpsb_cr.PCODE_RESET_GENERIC[0]`.  
**Observable**: Read reflects internal register state.

### Register: `pma_virtual_u2c_pqsigs`
**Trigger 1**: SW WRITES `u2c_cpd_preq`.  
**Side Effect**: If `signal_cpd_preq(true)` is executed:
- Hardware asserts the `cpd_preq` signal downstream.
- Triggers a sideband message to update the power state of a connected device.  
**Observable**: Success is reflected in downstream hardware's behavior.
**Trigger 2**: SW WRITES to `signal_q_req_b`.  
**Side Effect**: Updates the state of the queue request pins (`INF`, `CFCPWR`, `CFCCLR`).  

---

### Register: `RESET_BUS_COMMAND`
**Trigger**: SW WRITES `RESET_BUS_COMMAND` with the `Run_Busy` field asserted.  
**Side Effect**: Sends a reset command with parameters (`Opcode`, `Payload`) to UCIE.  
**Observable**: Hardware clears `Run_Busy`. Result depends on UCIE’s acknowledgment.

```mermaid
sequenceDiagram
    participant SW as Software
    participant REG as `RESET_BUS_COMMAND`
    participant UCIE as UCIE Unit
    SW->>REG: Write `Run_Busy` With Opcode, Payload
    REG->>UCIE: Execute Reset Command (async)
    UCIE->>REG: Clear `Run_Busy` on complete
    REG-->>SW: Status observable in `Run_Busy`
```

---

### Register: `CCP_HWP_STATUS`
**Trigger**: SW WRITES `CCP_HWP_STATUS`.  
**Side Effect**: Triggers updates to the performance-monitoring state of internal resources based on set bits.  
**Observable**: When the fields are appropriately configured, sideband messages update relevant hardware modules.

### Register: `SIDE_RESET_CCP`
**Trigger**: SW WRITES field `Ccp`.  
**Side Effect**: Hardware transitions between reset-asserted and reset-cleared states for CCP modules.
**Observable**: Transition events propagate to all sub-components (`Tops`, `Modules`).

---

## PORT Interface Interactions
- There are no explicit port IO callbacks in this design.

---

## Interrupt and Event Workflows

Interrupts/events are generated primarily based on asynchronous signal assertions or transformation of `Run_Busy`, `Monitor_Overflow`, or equivalent fields.  

1. **Global Timer Events**:  
   Registers like `TSC100_TIMER` handle timer events:
   - Timer expiration raises a fast path interrupt via `FASTPATH_GLOBAL`.
   - SW must check `Run_Busy` and clear it post-handle.

2. **Side Reset Events**:  
   `SIDE_RESET_CCP` handles per-IP reset signals. A reset toggle updates internal state per the hardware mapping.

---

## Initialisation Sequence

| Step | Register                        | Value        | Purpose                                   |
|------|---------------------------------|--------------|-------------------------------------------|
| 1    | `RESET_START_STATUS`             | 0x0          | Clear initial state flags                |
| 2    | `RESET_BUS_COMMAND`              | 0x1          | Initialize reset sequence                |
| 3    | `FASTPATH_GLOBAL`                | Enable flags | Enable all necessary components          |

---

## Common Programming Model

### Pseudocode
```c
void init_device() {
    write_register(RESET_START_STATUS, 0);  // Clear reset flags
    write_register(RESET_BUS_COMMAND, 1);  // Begin reset
}

void setup_device() {
    write_register(FASTPATH_GLOBAL, ENABLE_ALL);
}

void operate_device() {
    while (!check_interrupt()) {
        // Poll status
        uint64_t status = read_register(STATUS_REGISTER);
        process_status(status);
    }
}

void handle_interrupt() {
    if (is_fastpath(TIMER_EVENT)) {
        clear_register(TSC100_TIMER);
    }
}

void shutdown_device() {
    write_register(CORE_DISABLE, 1);  // Power down gracefully
}
```

---

## Pitfalls and Side-Effect Notes
1. **Write-One-to-Clear Fields**: Fields like `Run_Busy` require SW to write a `1` to clear them after completion.
2. **Non-Blocking Operations**: Certain register writes (e.g., `MONITOR_COPY_COMMAND`) are asynchronous and may leave `Run_Busy` hanging if improperly sequenced.
3. **Field Overwrites**: Ensure partial writes do not overwrite reserved bits—use masked operations.

Always validate hardware state in connected dependent devices after writes to avoid race conditions.