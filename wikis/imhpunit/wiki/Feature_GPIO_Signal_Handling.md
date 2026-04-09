# GPIO Signal Handling  
Facilitates general-purpose input/output signals for communication and controls (e.g., MEMHOT and MEMTRIP).

## 1. Feature Overview  
The GPIO (General-Purpose Input/Output) Signal Handling feature provides a programmable interface to monitor and control signal states within the platform. This mechanism supports critical hardware operations such as fast-path signals and hardware-driven overrides. Example supported signals include MEMHOT and MEMTRIP, utilized for thermal protection and error handling.  

This feature models the behavior of hardware GPIO pins and their integration with firmware or software to ensure reliable system operation during events like thermal excursions, power interrupts, or machine check errors.

## 2. Implementation Summary  
The feature is implemented using a combination of banks, registers, and fields within the device graph. These elements are responsible for signal routing, masking, and interaction with software handlers. Key components include:  
- **BANK `io_regs`**: Houses critical registers like `IO_ADR_CONTROL` and `IO_ADR_STATUS`. These handle ADR fast-path signals and overrides.  
- **BANK `pm_signals`**: Contains registers for power and reset signals, such as `pwrgood_rst_b` and `start_pmsync_handshake`.  
- **BANK `scu_gpsb_cr`**: Includes resources for RAS event signaling and logging, like `SYSTEM_RAS_EVENT` and `PCU_MISC_LOG`.  
- **Active Register**: `IO_THROTTLE_SIGNALS_OVERRIDE` in particular is central to handling hardware throttle injections. This ties GPIO actions to firmware-level callbacks.  

These elements collaborate to detect, log, and manipulate signal states dynamically, ensuring hardware-software synchronization.

## 3. Register / Interface Map  
| Name                                         | Type     | Purpose                                                                                   |  
|----------------------------------------------|----------|-------------------------------------------------------------------------------------------|  
| `IO_ADR_BIT_INDICATORS`                      | Register | Tracks sources for ADR fast-path signals in the `IO_FASTPATH_GLOBAL.ADR_REQ`.             |  
| `IO_ADR_CONTROL`                             | Register | Configures ADR pin override values.                                                      |  
| `IO_ADR_STATUS`                              | Register | Reflects real-time ADR pin values.                                                       |  
| `IO_THROTTLE_SIGNALS_OVERRIDE` (`active`)    | Register | Enables direct control over throttle behaviors, facilitating firmware callbacks.          |  
| `UC_ERR_CTRL`                                | Register | Manages detection and signaling of uncorrectable errors.                                  |  
| `SYSTEM_RAS_EVENT`                           | Register | Processes system-wide RAS events triggered externally.                                   |  
| `THERMTRIP_CONFIG_CFG`                       | Register | Configures Thermtrip signaling thresholds.                                                |  
| `pwrgood_rst_b / uc_rst_b`                   | Register | Tracks power reset and signal restart state in `pm_signals`.                              |  

## 4. Behaviour Description  
1. **Initialization**:  
   - Firmware programs control registers like `IO_ADR_CONTROL` to define signal policies and mask unwanted inputs.  
   - Power initialization sequences are monitored through signals such as `pwrgood_rst_b`.  

2. **Monitoring**:  
   - GPIO logic continuously polls or is event-triggered to detect signal changes (e.g., MEMHOT trip).  
   - Critical signals are logged in system registers like `SYSTEM_RAS_EVENT`.  

3. **Hardware Overrides**:  
   - The `IO_THROTTLE_SIGNALS_OVERRIDE` register allows the firmware to directly modify throttle states.  
   - Writing to specific fields triggers actions, such as `imh_external_prochot_handler` for external prochot signals.  

4. **State Management**:  
   - Signal state is dynamically updated in real time as values propagate through registers like `IO_ADR_STATUS`.  
   - Hardware-driven interrupt behaviors, such as Thermtrip, ensure minimal firmware intervention.  

## 5. Sequence Diagram  
```mermaid
sequenceDiagram  
    participant Firmware   
    participant GPIO_Register  
    participant Signal_Logic  

    Firmware->>GPIO_Register: Initialize `IO_ADR_CONTROL` to mask unwanted signals  
    GPIO_Register->>Signal_Logic: Poll hardware pins for changes  
    Signal_Logic->>GPIO_Register: Propagate signal state to `IO_ADR_STATUS`  
    GPIO_Register->>Firmware: Notify firmware of state change if unmasked  
    Firmware->>GPIO_Register: Trigger hardware override (e.g., write to `IO_THROTTLE_SIGNALS_OVERRIDE`)  
    GPIO_Register->>Signal_Logic: Invoke override handler (`imh_external_prochot_handler`)  
    Signal_Logic->>Firmware: Update and log event in `SYSTEM_RAS_EVENT`  
```

## 6. Software Programming Guide  
To leverage GPIO Signal Handling in firmware or driver development:  
1. **Initialization**:  
   - Program `IO_ADR_CONTROL` to define signal override and default behaviors.  
   - Set up masks and enable fields in registers like `UC_ERR_CTRL` to capture critical events.  

2. **Runtime Operations**:  
   - Poll `IO_ADR_STATUS` to monitor real-time hardware signal changes.  
   - Process interrupts generated via system events (e.g., Thermtrip).  

3. **Override Control**:  
   - Write to `IO_THROTTLE_SIGNALS_OVERRIDE` to adjust throttle states dynamically. E.g., invoke `write_action` for `Throttle_X_Hw_Inject`.  

4. **Cleanup**:  
   - Clear interrupt flags and reset registers during shutdown to avoid leftover states.  

## 7. Notes / Limitations  
- **Simulation-Specific Behavior**:  
  In simulation environments, certain GPIO signals (e.g., Thermtrip) may trigger without actual hardware events. These provide functional coverage but are not tied to real hardware.  

- **Unimplemented Stubs**:  
  Registers like `IO_FASTPATH_DTD_AGGREGATOR` have placeholder values and may not exhibit full functionality in early firmware versions.  

- **Latency**:  
  Signal propagation from hardware pins to firmware can experience minimal delays due to finite polling intervals.  

- **Dependencies**:  
  This feature requires a properly configured power management system (`pm_signals` bank) to ensure synchronized startup and fault signaling.