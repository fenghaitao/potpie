# Active Registers and Side-Effects Documentation

---

## **Overview**
An "active register" in the context of device modeling is a register whose Design Modeling Language (DML) source contains callbacks such as `read`, `write`, `after_write`, `before_write`, or field-level method hooks. These registers are marked by their side-effects, which may include the following behaviors:
- **Updating internal state:** Modifying internal data structures or control flags.
- **Raising signals:** Triggering events or interrupts to notify other hardware or software layers.
- **Posting events:** Queuing system events that require software handlers.
- **Updating dependent registers or triggering DMA operations:** Initiating further register cascades or data transfers.

### **DML Callbacks in Registers**
1. **Direct register callbacks:** These operate at the register level and are triggered during read/write actions. Examples include `read_register`, `write_register`, or update methods like `sync_value`.
2. **Field-level callbacks:** These are triggered for specific fields in a register, such as `write_action`, `get_bit`, or `soft_reset_action`. Field-level hooks operate within bit ranges and manage granular operations like field validation, masking, or computation.

For driver developers, understanding these callbacks is critical to:
- Managing hardware/software interactions correctly.
- Predicting and handling side-effects during register access.
- Avoiding unintended behavior caused by missequenced writes or unhandled interrupts.

---

## **Active Register Summary Table**

| **Register Name**               | **Bank**                          | **Callback Types**                | **Side-Effect Summary**                                                                               |
|----------------------------------|-----------------------------------|------------------------------------|-------------------------------------------------------------------------------------------------------|
| `IO_CORE_A2P_REQUEST_AGGREGATOR`| `imh2_punit_fmod_m4.io_regs`      | Field: `get_bit`                  | Computes per-core ACP request state.                                                                 |
| `IO_CORE_ACODE_READY`           | `imh2_punit_fmod_m4.io_regs`      | Field: `get_bit`                  | Tracks cores' A-code readiness.                                                                      |
| `IO_CORE_P_REQ`                 | `imh2_punit_fmod_m4.io_regs`      | Direct: `sync_value`              | Updates multiple dependent states for voting threads, energy, and P-states.                          |
| `IO_GLOBAL_RESET`               | `imh2_punit_fmod_m4.io_regs`      | Field: `write_action`, `get`      | Triggers device resets, fast-path updates.                                                           |
| `IO_FASTPATH_GLOBAL`            | `imh2_punit_fmod_m4.io_regs`      | Direct: `read_register`, `clear`  | Clears fast-path triggers; linked to thread and uncore states.                                        |
| `IO_HPM_CREDIT_INFINITE`        | `imh2_punit_fmod_m4.io_regs`      | Direct: `get`, `read_register`    | Computes aggregated credits for hardware agents.                                                     |
| `IO_FWTRACE_PAYLOAD`            | `imh2_punit_fmod_m4.io_regs`      | Direct: `write_register`          | Processes debug messages in DTF trace interface.                                                     |
| `IO_THERM_INDICATIONS`          | `imh2_punit_fmod_m4.io_regs`      | Field: `write_action`             | Manages global P-State semaphore and PMAX resets for thermal events.                                 |
| `IO_TELE_SRAM_MAILBOX_INTERFACE`| `imh2_punit_fmod_m4.io_regs`      | Field: `write_action`, `post`     | Handles crash log dumps and telemetry data transfers through firmware run sequences.                 |
| `THREAD_P_REQ`                  | `imh2_punit_fmod_m4.scu_gpsb_cr`  | Direct: `write_register`          | Notifies thread-specific P-state and fast-path updates.                                               |

---

## **Per-Register Details**

### **`IO_CORE_A2P_REQUEST_AGGREGATOR`**
**Bank**: `imh2_punit_fmod_m4.io_regs`  
**Fields**:
- `Core_Mask` — `[31:0]` (Read-only)

#### Read Behavior
- Field `Core_Mask` uses the `get_bit` method callback.
- **Action:** On read, retrieves per-core request state (`A2p.val`) from `SCU_PMSB_CR.PMA_VIRTUAL_SIG` signals.

#### Write Behavior
- *No direct write behavior.*

#### Side Effects
- **Software implications:** Provides dynamic state for per-core ACP access statuses.
- **Hardware dependencies:** Reads signal statuses from SCU (System Control Unit).

#### Example Usage
```c
status = read(IO_CORE_A2P_REQUEST_AGGREGATOR.Core_Mask);
```

---

### **`IO_CORE_P_REQ`**
**Bank**: `imh2_punit_fmod_m4.io_regs`  
**Fields**:
- *None (array-mapped register)*

#### Read Behavior
- *No direct read callbacks.*

#### Write Behavior
- Direct callback `sync_value()` dynamically computes fields like `CORE_TURBO_DISABLE`, `VOTE_REQUEST`, `MIN_P_STATE`.

#### Side Effects
- Updates thread energy efficiency, turbo disable states.
- Coordinates adjacent threads for policy aggregation.

#### Example Usage
```c
write(IO_CORE_P_REQ[0x1]); // Applies P-state updates for threads.
```

---

### **`IO_GLOBAL_RESET`**
**Bank**: `imh2_punit_fmod_m4.io_regs`  
**Fields**:
- `Safe_Mode` — `[31:31]` (Read-Write)
- `Fast_Path_Set_All` — `[30:30]` (Write-Only)

#### Read Behavior
- *No specific read methods defined.*

#### Write Behavior
- `write_action`: Ensures all fast-path registers are updated, clears dependency.
- Updates thermal reset/fast reset sequences for dependent registers.

#### Side Effects
- Raises hardware signals for warm/cold resets.
- Notifies dependent registers of reset state.

#### Example Usage
```c
write(IO_GLOBAL_RESET.Fast_Path_Set_All, 1); // Manually assert fast-path updates.
```

---

### **`IO_TPMI_RAM_CONFIG`**
**Bank**: `imh2_punit_fmod_m4.io_regs`  
**Fields**:
- `Tpmi_Ram_Size` — `[1:0]` (Read-Write)

#### Behaviors
- **Callbacks:** `after_hard_reset` and `init`.
- Dynamically initializes TPMI RAM size based on register straps or defaults.

#### Side Effects
- Modifies storage configuration globally.

---

## **Side-Effect Dependency Graph**

```mermaid
flowchart TD
    subgraph Thermal-Throttling
        THERM-->THROTTLE
        THROTTLE-->HPM_CREDITS
    end

    subgraph System-Reset
        RESET-->FASTPATH
        RESET-->THREAD_P_REQ
    end

    subgraph Memory-Configuration
        HPM_STORAGE-->TPMI_RAM
    end

    SCU-->REQUESTS
    THREADS-->FASTPATH
```

---

## **Notes**
1. Some registers exhibit stubs or incomplete behaviors (e.g., `Fast_Path_Set_All` in `IO_GLOBAL_RESET`).
2. Ordering constraints exist for write callbacks in cascaded dependencies. Example: Never assert `FASTPATH_GLOBAL` prior to resolving dependencies in `IO_THREAD_P_REQ`.
3. Registers such as `IO_CORE_TELEM_BLOCKED` act purely as status indicators and must not be treated as actionable controls by software.
