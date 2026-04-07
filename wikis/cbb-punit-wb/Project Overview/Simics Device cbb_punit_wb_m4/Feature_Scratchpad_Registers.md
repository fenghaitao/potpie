# Hardware Feature Wiki: Scratchpad Registers

## 1. Feature Overview

The **Scratchpad Registers** provide a small, temporary storage mechanism within the hardware for software to read and write data during runtime. These registers serve as an efficient memory space where transient data can be manipulated without the overhead associated with accessing main memory or other high-latency storage. 

In essence, Scratchpad Registers act as a lightweight and accessible storage solution for scenarios like temporary calculations, inter-hardware communication, or fast data caching during performance-critical operations.

---

## 2. Implementation Summary

The **Scratchpad Registers** are implemented through a combination of DML (Device Modelling Language) templates and their related parameters/methods to define the behavior, access, and interactions of these hardware registers. Below are the key DML templates used to implement the feature:

- **`_bar_bank` (Back-end abstraction for register banks):** Provides the banking mechanism needed to organize the registers. Methods allow for comparisons between financial IDs (`fid`), BAR (Base Address Registers) numbers, and unique hardware address spaces.
- **`_bar_bank_io` (Memory I/O interactions):** Specifies the low-level I/O access handling for these memory-mapped registers, enabling generic memory transactions (reads and writes).
- **Supporting templates like `_fsm_delayed_event` and `_log_dst`:** Help in auxiliary behaviors like state machine notifications and value logging.

### Collaborative Role:
1. **Bank Organization**: `_bar_bank` enables logical grouping of Scratchpad Registers, allowing software to select specific banks based on identifiers.
2. **I/O Handlers**: `_bar_bank_io` drives how software can access the registers via programmed offsets and ensures correct data flow during memory operations.

---

## 3. Register / Interface Map

| Name            | Type              | Purpose                                                                                 |
|-----------------|------------------|-----------------------------------------------------------------------------------------|
| Scratchpad_Regs | Temporary Storage | Provides storage for volatile, temporary data required by firmware or system operations.|
| `_bar_bank`     | Bank Template     | Organizes registers into addressable banks.                                            |
| `_bar_bank_io`  | Method Interface  | Handles memory I/O access (reads/writes).                                              |

---

## 4. Behaviour Description

The **Scratchpad Registers** operate as follows:

1. **Logical Bank Assignment**:
   - When the feature is initialized, `_bar_bank` organizes the Scratchpad Registers logically based on unique `fid` and `bar_number` parameters.
   - This structure ensures that memory operations target the correct bank and avoid address conflicts.

2. **Memory Transactions**:
   - `_bar_bank_io` handles low-level memory access. For example, when a software module writes a value to a specified register offset, the `io_memory_access` method intercepts, validates, and processes the transaction.

3. **Runtime Usage**:
   - Software interacts with the registers by writing or reading specific offsets. Such actions may include temporary calculations, state storage, or scratch memory for ongoing operations.
   - Access checks confirm that the destination IDs (device identifiers) align with the current bank.

4. **State Machine Integration**:
   - Auxiliary templates (`_fsm_*`) allow for event-driven interaction and updates to internal Scratchpad Register states when certain hardware events occur.

---

## 5. Sequence Diagram

Here is a simplified **interaction diagram** for software accessing and writing to a Scratchpad Register:

```mermaid
sequenceDiagram
    participant SW as Software (Driver/Firmware)
    participant HW as Hardware (Scratchpad Implementation)
    SW->>HW: Request write to Scratchpad Register (offset/data)
    HW->>HW: Locate Logical Bank (_bar_bank.bank_matches)
    HW->>HW: Perform io_memory_access (validate and store data)
    HW-->>SW: Write Ack or Error (if invalid offset/bank)
    SW->>HW: Request read from Scratchpad Register (offset)
    HW->>HW: Retrieve data from bank/io_memory_access
    HW-->>SW: Return data
```

---

## 6. Software Programming Guide

To make use of the **Scratchpad Registers**, software (driver/firmware) developers must follow this guide:

1. **Initialization**: 
   - Confirm that the hardware subsystem supporting Scratchpad Registers is enabled.
   - Request and verify the `fid` and `bar_number` identifiers for the intended bank.

2. **Runtime Access**:
   - To write:
     - Generate a memory write request specifying the destination bank, offset, and data.
     - Ensure the `io_memory_access` method confirms the write validity.
   - To read:
     - Generate a memory read request from the targeted offset.

3. **Cleanup** (if applicable):
   - Ensure no software processes hold open references to invalidated Scratchpad Register offsets or data.
   - Disable Scratchpad Register access if the feature setup includes power-saving or sleep-mode routines.

---

## 7. Notes / Limitations

- **Simulation-Specific Behavior**:
  - Certain methods like `_fsm_qualname` exhibit memory leaks in simulated environments; refer to internal documentation for cleanup procedures.
  - The `_log_dst` template uses conditional checks that may introduce slight computation overhead during logging.

- **Unimplemented Stubs**: 
  - The provided `_fsm_delayed_event` implementation lacks certain state handler methods necessary for full event-driven integration.

- **Specific Event Handling**:
  - Some event-driven interactions (triggered by `_fsm_*` templates) are left as placeholders in the device graph pending further application definition. 

--- 

This completes the documentation for the **Scratchpad Registers** feature. For further development specifics, refer to the associated hardware/software design files found in the internal repository.