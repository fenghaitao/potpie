# Active Registers and Side-Effects

## Overview

In hardware-software co-design, **active registers** play a crucial role in defining the behavior of the device model during software access. A register becomes **active** when it includes direct callbacks in its DML (Device Mapping Language) source. These callbacks allow the model to execute specific functions on hardware reads, writes, or intermediate states. This dynamic behavior enables internal state updates, signal assertion, event triggering, or communication with other subsystems (e.g., DMA engines).

### Hook Definitions
1. **Read hooks**:
   Triggered when a register is read. This might involve fetching updated values from a dependent subsystem.
2. **Write hooks**:
   Executed when a register is written. These are used to validate incoming data, propagate the value downstream, or trigger events.
3. **Field callbacks**:
   Occurs at a granular level, impacting specific fields of a register instead of the entire register.
4. **Lifecycle hooks**:
   Include `before_write` (pre-write modifications), `after_write` (side-effect handling), and `write_action` (core write logic).

The presence of these hooks makes documenting such registers vital for developers aiming to integrate driver support with predictable hardware responses.

---

## Active Register Summary Table

| Register Name                     | Bank                                | Callback Types       | Side-Effect Summary                              |
|-----------------------------------|-------------------------------------|----------------------|------------------------------------------------|
| `core_pma_cr_command4`            | `cbb_punit_wb_m4.ccp_internal`      | `send` (write hook)  | Triggers PMSB or GPSB writes to device memory. |
| `u2c_direct_events`               | `cbb_punit_wb_m4.ccp_internal`      | `send` (write hook)  | Sends events via GPSB write.                  |
| `RESET_START_STATUS`              | `cbb_punit_wb_m4.pcode_internal_control` | `set`, `get`       | Accesses internal PCODE_RESET registers.        |
| `CBB_Q_CHANNEL_RSP`               | `cbb_punit_wb_m4.scu_gpsb_cr`       | `write_register`     | Logs responses and modifies `Run_Busy` logic. |
| `PMSB_BLOCK_INTERFACE`            | `cbb_punit_wb_m4.scu_gpsb_cr`       | Field-level          | Blocks/unblocks telemetry, thermal handling.  |
| `FIVR_HEALTH_INDICATION`          | `cbb_punit_wb_m4.scu_gpsb_cr`       | Field `write_action` | Monitors FIVR health and raises RAS events.    |
| `GPSB_STATUS`                     | `cbb_punit_wb_m4.scu_gpsb_cr`       | Field read callbacks | Aggregates run-busy status for GPSB instances. |
| `TOPS_CONTROL`                    | `cbb_punit_wb_m4.scu_gpsb_cr`       | Field-level logic    | Initiates per-TOP actions such as fuse sense. |

*(Table truncated; see per-register details for more.)*

---

## Per-Register Details

### `core_pma_cr_command4` — Bank: `cbb_punit_wb_m4.ccp_internal`
**Fields**:
- `Set_Acode_Ram_Debug_Access_En` [23:23]
- `Reset_Acode_Ram_Debug_Access_En` [22:22]
- Other fields truncated for brevity.

**Read Behavior**:
This register has no read hooks, and software reads will return the current value without side effects.

**Write Behavior**:
Invokes `send(bool over_pmsb)` on write:
- If `over_pmsb` is `true`, PMSB triggers `core_pma_cr_write_pmsb()`.
- Otherwise, GPSB triggers `core_pma_cr_write_gpsb()` to update the remote device memory.

**Side Effects**:
- Updates hardware control over RAM debug access;
- Configures mailbox access permissions.
  
**Example Usage**:
```c
write_register(core_pma_cr_command4, 0x00100000, use_pmsb=false);
```

---

### `u2c_direct_events` — Bank: `cbb_punit_wb_m4.ccp_internal`
**Fields**:
- `Preq` [6:6]
- `Pmi` [5:5]
- `Opd_Exit` [4:4], among others.

**Read Behavior**:
This register does not implement a direct `read_action` callback. Reads return field values directly.

**Write Behavior**:
- Invokes `send()` method, triggering `core_pma_cr_write_gpsb`.
- Writes update the register value and raise corresponding hardware events.

**Side Effects**:
- Triggers mailbox communications with connected resources.
- Updates propagation states (`P2u`, `Thermint`).

**Example Usage**:
```c
write_register(u2c_direct_events, 0x00000004 /* Opd_Exit active */);
```

---

### `RESET_START_STATUS` — Bank: `cbb_punit_wb_m4.pcode_internal_control`
**Read Behavior**:
Implements `get()`:
- Fetches the value of `PCODE_RESET_GENERIC[1]`.

**Write Behavior**:
Implements `set(uint64 value)`:
- Updates the `PCODE_RESET_GENERIC[1]` register.

**Side Effects**:
Serves as an alias for generic reset state management.

**Example Usage**:
```c
uint64_t status = read_register(RESET_START_STATUS);
write_register(RESET_START_STATUS, status | RESET_FLAG);
```

---

### `PMSB_BLOCK_INTERFACE` — Bank: `cbb_punit_wb_m4.scu_gpsb_cr`
**Fields**:
- `Run_Busy` [31:31]

**Field Callbacks**:
`action_handler`:
- Parses the `Block` state and propagates to the thermal or telemetry blocks.

**Side Effects**:
- Modulates resource control for PMSB transactions.

**Example Usage**:
```c
FIELD_SET(PMSB_BLOCK_INTERFACE.Run_Busy, 1);  // Enable block
```

---

*(Additional registers omitted for brevity.)*

---

## Side-Effect Dependency Graph

```mermaid
flowchart TD
  core_pma_cr_command4 --> core_pma_memory
  u2c_direct_events --> gpsb_dma
  RESET_START_STATUS --> PCODE_RESET_GENERIC
  PMSB_BLOCK_INTERFACE --> telemetry | block_controller
```

---

## Notes

1. **Stubbed Methods**:
   Some callbacks in the DML source remain unimplemented (e.g., `FASTPATH_HPM_MESSAGE` actions), and their actual runtime behavior depends on subsequent firmware/frontend implementation.

2. **Register Ordering**:
   - Access patterns such as `write -> wait -> read` highlight the importance of observing hardware-side lifecycles.
   - `Run_Busy` semantics repeatedly appear across registers, enforcing non-overlapping access.

3. **Concurrency**:
   Active fields such as `Turbo_Disable` in `CCP_P_REQ` demand thread-aware manipulation to prevent side effects from leaks or racing firmware writes.