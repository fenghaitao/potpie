# Output Interfaces (Connects)

## Overview
CONNECT nodes represent the outbound communication channels of the `imh2_punit_fmod_m4` device. These channels ensure its integration with other devices, buses, or subsystems within the system architecture. Each CONNECT node facilitates a unique interface with external dependencies or hardware, applying methods where necessary to perform specific actions or signal changes.

The purpose of this document is to detail the function, target interfaces, and implementation of these nodes for greater insight into their operation within the broader hardware-software ecosystem.

---

## Connection Summary Table

| Connect Name                       | Target Interface/Type       | Purpose                                                                                      |
|------------------------------------|-----------------------------|----------------------------------------------------------------------------------------------|
| `DISABLE`                          | `signal`                    | Disables the Xtensa microcontroller.                                                       |
| `PMDOWN`                           | `pmdown`                    | Optional configuration for power management down interface.                                 |
| `config_ack`                       | `signal_conn_required`      | Acknowledge configuration signals.                                                         |
| `cpu`                              | `processor_info_v2`, `stall`| Connects TIE ports and controls CPU halt/release.                                           |
| `hpm_sram`                         | `image_interface_t`         | Provides read/write access to HPM SRAM.                                                    |
| `hwrs_pmsync_handshake_done`       | `signal_conn_required`      | Indicates PMSYNC handshake completion.                                                     |
| `irq_dev`                          | `signal`                    | Connects to the CPU for interrupt delivery.                                                |
| `memhot_*` & `memtrip_*` families  | `signal_output`             | Memory hot/thermal events signaling to GPIO or other targets.                              |
| `o_*` family (e.g., `o_punit_*`)   | Various                     | Outbound pins or outputs for system signals, based on use cases such as wake signals, fatal error signaling, etc. |
| `ram`                              | `ram`                       | Connects to internal/external RAM resources.                                               |
| `reset`                            | `signal`                    | CPU reset interface connector.                                                             |
| `sb_router` & `pmsb_router`        | `iosf_sb_send_punit`        | Router interfaces for sideband communication.                                              |
| `vector_sel`                       | `signal`                    | Optional reset vector selection for the CPU.                                               |

---

## Per-Connect Details

### CONNECT: `DISABLE`
**Purpose:**  
Provides functionality to raise or lower the signal to disable the Xtensa microcontroller.  

**Interface/Target:**  
`signal`  

**Key Methods:**
- **`raise`**: Signals the disabling of the microcontroller.  
```dml
method raise() {
    if (this.obj)
        this.signal.signal_raise();
}
```
- **`clear`**: Clears the disable signal.  
```dml
method clear() {
    if (this.obj)
        this.signal.signal_lower();
}
```

---

### CONNECT: `PMDOWN`
**Purpose:**  
A power management interface configured as "optional."  

**Interface/Target:**  
`pmdown`  

---

### CONNECT: `config_ack`
**Purpose:**  
Signals the completion of a configuration acknowledgment.  

**Interface/Target:**  
`signal_conn_required`  

---

### CONNECT: `cpu`
**Purpose:**  
Connects TIE Input/Output ports, controlling halt/release of the Xtensa CPU.  

**Interface/Target:**  
Two interfaces: `processor_info_v2` (halt/release handling) and `stall`.  

---

### CONNECT: `hpm_sram`
**Purpose:**  
Provides an interface for accessing HPM SRAM memory, including read/write functionality.  

**Interface/Target:**  
`image_interface_t`  

**Key Methods:**
- `init`: Initializes the memory interface.  
- `read`: Reads data from the specified address.  
- `write`: Writes data to the specified memory location.  

```dml
method write(uint8* data, uint64 addr, uint64 len) {
    this.image->write(this.obj, data, addr, len);
}
```

---

### CONNECT: `hwrs_pmsync_handshake_done`
**Purpose:**  
Indicates when the PMSYNC handshake has completed successfully.  

**Interface/Target:**  
`signal_conn_required`  

---

### CONNECT: `irq_dev`
**Purpose:**  
Handles interrupt signals from the CPU. Supports multiple interrupts, as designated by `SUPPORT_IRQ_NUMBERS`.  

**Interface/Target:**  
`signal`  

---

### MEMHOT/MEMTRIP Connects
These collectively signal memory thermal or power conditions. They include:  
- `memhot_in_2_mc`
- `memhot_out_2_gpio`
- `memtrip_2_thermtrip`  

**Purpose:**  
Signal changes in memory/power states and log transitions.  

**Interface/Target:**  
`signal_output`

**Key Methods:**
- `on_signal_change`: Logs transitions between assert/de-assert states.  

```dml
method on_signal_change() {
    if (this.get_level()) {
        log info, 2: "memtrip_2_thermtrip from de-assert to assert";
    } else  {
        log info, 2: "memtrip_2_thermtrip from assert to de-assert";
    }        
}
```

---

### SB/PMSB Routers
**Purpose:**  
Route sideband signals and manage payload headers.  

**Interfaces/Targets:**  
`iosf_sb_send_punit`, `iosf_sb_completion`.  

**Key Methods:**
- `dest_id_remap`: Maps device destination IDs.  

```dml
method dest_id_remap(uint32 dst_id) -> (uint32) {
    return wa_pmsb_dest_id.remap(dst_id);
}
```

---

### CONNECT: `vector_sel`
**Purpose:**  
Optional interface for selecting the CPU reset vector.  

**Interface/Target:**  
`signal`

---

## System Connectivity Diagram

```mermaid
flowchart TD
    Device["imh2_punit_fmod_m4"]
    CPU["CPU"]
    Memory["Memory Space / RAM"]
    IRQ["IRQ Device"]
    GPIO["GPIO"]
    Router["Sideband Router"]

    Device --> |"cpu"| CPU
    Device --> |"reset, vector_sel"| CPU
    Device --> |"phys_mem"| Memory
    Device --> |"irq_dev"| IRQ
    Device --> |"memhot_out, memtrip"| GPIO
    Device --> |"sb_router, pmsb_router"| Router
``` 

This diagram represents a high-level view of the connectivity between `imh2_punit_fmod_m4` and its dependent external interfaces, with key outbound paths highlighted.