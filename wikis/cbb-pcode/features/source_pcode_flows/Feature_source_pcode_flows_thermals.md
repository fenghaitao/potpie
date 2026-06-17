Feature Name
- source_pcode_flows_thermals — Thermal sampling, aggregation, and reporting for CCP/CLR/SA/UCIe sensors

Feature Description
- This cluster implements periodic thermal monitoring for the pcode firmware: it samples temperature sensors across the chip (CCP cores, CLR/FIVR sensors, System Agent, UCIe sensors), validates sensor health, aggregates min/max and averaged values, applies filtering, updates thermal status registers and interrupt thresholds, and sends compiled thermal reports to higher-level consumers (IMH and Telemetry). The feature solves the need to:
  - convert many raw DTS/I/O sensor readings into stable thermal metrics;
  - detect and report Out-Of-Spec (OOS) and throttling conditions;
  - compute margins-to-control and prochot/power/current limits; and
  - keep hardware status registers and external telemetry/IMH up-to-date with minimal jitter using filtering/EMA and timing checks.

Key Classes and Functions
- init (source/pcode/flows/thermals/thermal_sampling.cpp:10)
  - Initialize thermal sampling state: read fuse temperature limits, set default safe ranges for CCP/FIVR/SA/CLR components, mark thermal stages incomplete.
- z (source/pcode/flows/thermals/thermal_sampling.cpp:27)
  - Initialize internal temperature tracking arrays for all CCPs and FIVRs using defaults derived from fuse values (helper during sampling init).
- min_max_io_to_struct (source/pcode/flows/thermals/thermal_sampling.cpp:63)
  - Convert raw IO-format temperature values collected from CCP cores into a MinMaxTemperature structure; handles ordering and merging of min/max values.
- sample_ccps_temps_tx (source/pcode/flows/thermals/thermal_sampling.cpp:73)
  - Iterate enabled CCPs and sample IA/ATOM and MLC/SA sensors per core/cluster; compute per-CCP min/max and aggregate values used by reporting.
- sample_clr_and_sa_temps_tx (source/pcode/flows/thermals/thermal_sampling.cpp:126)
  - Sample and aggregate CLR (per-FIVR) and SA sensors by reading multiple DTS inputs, combining readings, and emitting trace messages for thermal monitoring.
- calc_soc_and_mcp_max_temps (source/pcode/flows/thermals/thermal_sampling.cpp:220)
  - Compute aggregate SOC min/max temperatures by combining CLR, CCP, and SA readings; update trace messages and diagnostic features with the computed extrema.
- are_all_sensors_valid (source/pcode/flows/thermals/thermal_sampling.cpp:243)
  - Validate status of all thermal sensors (IA big-cores / atoms / CCF / SOC) by checking hardware registers against expected masks to ensure data integrity before trusting samples.
- update_ucie_temperatures (source/pcode/flows/thermals/thermal_sampling.cpp:294)
  - Sample and update UCIe temperature readings (SOC1/SOC2) during reset/training; used for UCIe multi-die training initialization.
- wait_for_ucie_sensors_valid_for_training (source/pcode/flows/thermals/thermal_sampling.cpp:276)
  - Poll hardware until specified UCIe thermal sensors become valid, ensuring readiness for thermal training.
- check_last_start_time (source/pcode/flows/thermals/thermal_sampling.cpp:326)
  - Ensure minimum back-to-back interval has elapsed since the last start time; enforces timing restrictions on sampling/operations.
- report_tx (source/pcode/flows/thermals/thermal_report.cpp:99)
  - Main periodic reporting function. Samples time deltas, applies temperature filtering (if enabled), updates thermal registers, and triggers sending reports to IMH and Telemetry.
- update_ccp_therm_status_tx (source/pcode/flows/thermals/thermal_report.cpp:149)
  - Compute and update per-CCP thermal status registers, including deltas, exponential moving averages (EMA), and interrupt thresholds; write to hardware if values change.
- send_updated_report_to_imh (source/pcode/flows/thermals/thermal_report.cpp:193)
  - Compose socket message containing thermal metrics (OOS status, averages, margins, throttling times) and send the thermal report to IMH.
- send_updated_report_to_telemetry (source/pcode/flows/thermals/thermal_report.cpp:242)
  - Convert internal thermal metrics to fixed-point formats and update telemetry handler variables (temperatures, margins-to-control, throttling times, limit bits).
- init (source/pcode/flows/thermals/thermal_report.cpp:84)
  - Initialize reporting subsystem variables: filtering parameters, Tcontrol offsets from fuses, and initial telemetry/IMH state.

Local Interactions
- Central reporting path
  - report_tx is the main periodic entry point that orchestrates sampling → status update → reporting.
  - send_updated_report_to_telemetry is a central routine that collects computed metrics and performs many downstream updates and side-effects before publishing telemetry.
- Primary call relationships (approximate, derived from intra-cluster call edges)
  - send_updated_report_to_telemetry → init (in-cluster) (approximate)
  - send_updated_report_to_telemetry → report_tx (in-cluster)
  - send_updated_report_to_telemetry → update_thermal_monitor_vars (in-cluster) (inferred, unverified)
  - send_updated_report_to_telemetry → update_imh_interrupt_req (in-cluster)
  - send_updated_report_to_telemetry → update_ccp_therm_status_tx (in-cluster)
  - send_updated_report_to_telemetry → update_pp_and_package_therm_report_regs (in-cluster) (inferred, unverified)
  - send_updated_report_to_telemetry → send_updated_report_to_imh (in-cluster)
  - send_updated_report_to_telemetry → set_threshold_bits (in-cluster)
  - send_updated_report_to_telemetry → set_therm_monitor_bits (in-cluster)
  - send_updated_report_to_telemetry → set_prochot_bit (in-cluster)
  - send_updated_report_to_telemetry → set_power_limit_bits (in-cluster)
  - send_updated_report_to_telemetry → set_current_limit_status (in-cluster)
  - send_updated_report_to_telemetry → get_CCP_minmax_temp (in-cluster)
  - send_updated_report_to_telemetry → get_ALL_CCPS_minmax_temp (in-cluster)
  - send_updated_report_to_telemetry → get_CLR_minmax_temp (in-cluster)
  - send_updated_report_to_telemetry → get_soc_minmax_temp (in-cluster)
  - send_updated_report_to_telemetry → get_max_temperature_ccp_id (in-cluster)
  - send_updated_report_to_telemetry → get_min_temperature_ccp_id (in-cluster)
- Other relationships
  - check_last_start_time → register_transactions (in-cluster)
  - check_last_start_time → init (in-cluster)

(approximate call graph)
Note: only relationships present in the supplied intra-cluster call edges are asserted below; other edges are left out or marked inferred.
Mermaid sequence (approximate):
sequenceDiagram
    participant Sender as send_updated_report_to_telemetry
    participant Init as init (thermal_report.cpp)
    participant Report as report_tx
    participant UpdateVars as update_thermal_monitor_vars
    participant IMHInt as update_imh_interrupt_req
    participant CCPStatus as update_ccp_therm_status_tx
    participant PPReg as update_pp_and_package_therm_report_regs
    participant IMH as send_updated_report_to_imh
    participant Thresholds as set_threshold_bits
    participant MonBits as set_therm_monitor_bits
    participant Prochot as set_prochot_bit
    participant PowerBits as set_power_limit_bits
    participant CurrentLimit as set_current_limit_status
    participant CCPMin as get_CCP_minmax_temp
    participant ALLCCPs as get_ALL_CCPS_minmax_temp
    participant CLRMin as get_CLR_minmax_temp
    participant SOCMin as get_soc_minmax_temp
    participant MaxCCP as get_max_temperature_ccp_id
    participant MinCCP as get_min_temperature_ccp_id

    Sender->>Init: initialize reporting state (in-cluster)
    Sender->>Report: trigger/report aggregation
    Sender->>UpdateVars: update monitor vars (inferred, unverified)
    Sender->>IMHInt: update IMH interrupt requests
    Sender->>CCPStatus: update per-CCP thermal status
    Sender->>PPReg: update package/PP regs (inferred, unverified)
    Sender->>IMH: send report to IMH
    Sender->>Thresholds: set threshold bits
    Sender->>MonBits: set therm monitor bits
    Sender->>Prochot: set prochot bit
    Sender->>PowerBits: set power limit bits
    Sender->>CurrentLimit: set current limit status
    Sender->>CCPMin: read per-CCP min/max
    Sender->>ALLCCPs: read all-CCP min/max
    Sender->>CLRMin: read CLR min/max
    Sender->>SOCMin: read SOC min/max
    Sender->>MaxCCP: get max-CCP id
    Sender->>MinCCP: get min-CCP id

External Dependencies
- External callers into this cluster (entry points)
  - update_thermal_monitor_vars
  - post_fw_update_init
  - update_imh_interrupt_req
  - get_CLR_minmax_temp
  - init (sampling/report)
  - wait_for_ucie_sensors_valid_for_training
  - get_CCP_minmax_temp
  - z
  - update_ucie_temperatures
  - get_INF_minmax_temp
- Functions / subsystems this cluster calls (external)
  - get_eff_tj_max — used to convert or cap temperature limits
  - maxT — temperature max helper
  - write — low-level MMIO/write to hardware registers
  - sample_tsc — for timing / elapsed-time sampling
  - read_from_ccpid — read per-CCP hardware registers / sensor I/O
  - fast_exp — numeric helper for exponential moving average / computations
  - get_all_ccp_with_enabled_cores_mask — to iterate enabled CCPs
  - write_portid_override — used for special register writes (hardware access)
  - REGISTER_FAST_EVENT_HANDLER — registers periodic/fast event handlers for sampling/reporting
- External systems / hardware touched
  - DTS/I/O temperature sensors: IA big-cores, ATOM, MLC, SA, CLR/FIVR, SOC, UCIe sensors
  - IMH (socket thermal report consumer)
  - Telemetry handler (fixed-point variables for system telemetry)
  - Hardware thermal status registers (per-CCP, package/PP, control/interrupt bits)
  - Hardware fuses (Tcontrol offsets and fuse-based temperature limits)
  - Power/current limit control mechanisms (prochot, throttling counters, limits)

Notes and Behavior Summary
- Sampling and aggregation:
  - Sampling is split across specialized routines: sample_ccps_temps_tx (CCPs) and sample_clr_and_sa_temps_tx (CLR/SA).
  - Aggregation produces per-CCP Min/Max structures and SOC-level extrema via calc_soc_and_mcp_max_temps.
  - min_max_io_to_struct normalizes IO ordering issues when converting raw sensor deliveries to usable min/max form.
- Health & training:
  - are_all_sensors_valid and wait_for_ucie_sensors_valid_for_training ensure sensors are healthy/ready before training/using their values.
  - update_ucie_temperatures is used during reset/training sequences for UCIe multi-die initialization.
- Filtering & stability:
  - Exponential moving average (EMA) filtering and other filtering parameters are applied in report_tx/update_ccp_therm_status_tx to reduce jitter before committing to hardware or reports.
- Reporting:
  - send_updated_report_to_imh compiles socket-format reports (OOS, averages, margins) while send_updated_report_to_telemetry converts and publishes telemetry variables and updates limit/status bits.
  - Hardware writes are performed only when calculated status differs from current registers, minimizing register churn.

This page is intended to help engineers quickly understand the thermal sampling → aggregation → reporting flow inside module::source/pcode/flows/thermals and to locate the main functions for changes or debugging.