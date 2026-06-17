Feature Name
- BIOS Mailbox (source_pcode_mailbox_bios)

Feature Description
- This feature implements the BIOS-facing mailbox command handling for the platform microcontroller (pcode). It exposes commands used by BIOS to read and write platform power-management and fabric configuration parameters (SSC control, core/ring mesh ratios, ICCP minimum license levels, ADR overrides, etc.). It validates mailbox requests, applies clipping/limits and fused defaults when appropriate, programs hardware overrides, and signals when power-workpoint recalculation is required.
- Several legacy/first-party delivery entry points are kept as stubs that assert/early-fail because on this platform BIOS mailbox delivery is handled via HPM — these functions are present for compatibility but not used.

Key Classes and Functions
- BIOSMailBox (source/pcode/mailbox/bios/bios_mbx.h:10)
  - Class that represents the BIOS mailbox handler. The header declares the constructor, init, parse_interface_fields, run_external_mailbox_command and other mailbox-related methods. The constructor ensures mailbox-related state/registers are zeroed.

- mailbox_fp_handler (source/pcode/mailbox/bios/bios_mbx.cpp:28)
  - Dead-code / compatibility placeholder for a first-party mailbox handler. It asserts/fails because mailbox delivery in the target environment is performed via HPM rather than this handler.

- parse_interface_fields (source/pcode/mailbox/bios/bios_mbx.cpp:45)
  - Dead-code placeholder for parsing mailbox interface fields supplied via non-HPM delivery. Asserts because BIOS mailbox delivery in this platform uses HPM and manual parsing is not required.

- write_pm_config_prog_ssc_control_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:64)
  - Handles the "program SSC control" mailbox command. Extracts the enable/disable flag from the mailbox parameters; if enabling SSC, reads fused SSC parameters, resolves an enable state and programs the target (FIVRPLL) register(s) via a dedicated register write sequence. On read, the corresponding read handler queries the hardware register and returns the resolved enable state.

- read_pm_config_prog_ssc_control_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:120)
  - Reads back SSC control state. Directly reads the SSC mode from the FIVRPLL hardware register and returns the resolved enable state to the requester.

- write_pm_config_min_iccp_level_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:98)
  - Processes the mailbox command to set the minimum ICCP license level for one or more CCPs. Validates the supplied CCP mask, updates the minimum license value in the CCP manager, and triggers a configuration update/notification.

- read_pm_config_min_iccp_level_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:133)
  - Returns the current ICCP minimum license level. Validates CCP configuration and retrieves the stored min-license value from the CCP manager.

- set_core_mesh_ratio_all_cores_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:145)
  - Sets core and ring mesh ratios across all available CCPs. Clips requested ratios against guaranteed limits for each CCP, programs the hardware overrides for core and ring mesh ratio (per-CCP), and signals a workpoint recalculation.

- set_core_mesh_ratio_read_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:169)
  - Mailbox read handler for mesh ratio. Retrieves BSP module (BSP = bootstrap processor) ratio and the current ring ratio, and returns them in the mailbox response.

- set_core_mesh_ratio_bsp_turbo_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:193)
  - Processes the BSP turbo command which sets the BSP/core mesh ratio and ring mesh ratio. Applies the same clipping and override rules as the "all cores" path and signals that workpoint calculation should be updated when overrides change.

- enhanced_adr_set_adr_ratio_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:230)
  - Sets an ADR (Adaptive Dynamic Refresh) override ratio for the ring fabric based on mailbox-supplied data. Programs the override for the ring fabric as requested.

- enhanced_adr_set_adr_timeouts_cmd (source/pcode/mailbox/bios/bios_mbx.cpp:242)
  - ADR timeout set command. Currently unsupported — implementation returns an illegal subcommand / unsupported error code.

- init (source/pcode/mailbox/bios/bios_mbx.h:12)
  - Initialization routine declared in the header. Prepares mailbox state and any required hardware/software structures. (See implementation declarations in the header.)

- run_external_mailbox_command (source/pcode/mailbox/bios/bios_mbx.h:14)
  - Entry point for executing an external mailbox command. Declared in the header as the interface used by the platform mailbox delivery mechanism (HPM) to invoke BIOS mailbox handlers.

Local Interactions
- Primary internal call patterns (as present in the local call graph):
  - write_pcu_misc_config_cmd → mailbox_fp_handler (source/pcode/mailbox/bios/...)
  - write_pcu_misc_config_cmd → init
  - write_pcu_misc_config_cmd → parse_interface_fields
  - write_pcu_misc_config_cmd → write_pm_config_prog_ssc_control_cmd
  - run_external_mailbox_command → mailbox_fp_handler
  - run_external_mailbox_command → init
  - run_external_mailbox_command → parse_interface_fields

- Notes:
  - mailbox_fp_handler and parse_interface_fields are effectively dead-code / compatibility shims on this platform; the real mailbox delivery happens via run_external_mailbox_command/HPM. They remain present for interface compatibility but assert if used.
  - Core/ring ratio setters (set_core_mesh_ratio_*) apply clipping rules and then trigger a "workpoint calculation" update. The notification mechanism is implemented outside this cluster (external call).

(approximate call graph)
- Mermaid sequence diagram (approximate call graph)
  - Note: diagram shows only the call relationships listed in the cluster call edges; some relationships are repeated in the source and have been collapsed for clarity.

  sequenceDiagram
    participant WR as write_pcu_misc_config_cmd
    participant RUN as run_external_mailbox_command
    participant MB as mailbox_fp_handler
    participant INIT as init
    participant PARSE as parse_interface_fields
    participant SSC as write_pm_config_prog_ssc_control_cmd

    WR->>MB: call (edge present)
    WR->>INIT: call (edge present)
    WR->>PARSE: call (edge present)
    WR->>SSC: call (edge present)

    RUN->>MB: call (edge present)
    RUN->>INIT: call (edge present)
    RUN->>PARSE: call (edge present)

- Inferred, unverified relationships:
  - Individual ratio-setters invoke external functions to apply per-CCP overrides and to signal workpoint recalculation (these external functions are not defined in this cluster and are listed in External Dependencies).
  - read/write SSC functions interact with a FIVRPLL register interface (hardware register writes/reads) — the low-level write primitive is external.

External Dependencies
- External functions and facilities this cluster calls (used to make policy/hardware changes and to query platform state):
  - zero_cmd (external primitive used when zeroing mailbox state)
  - write (low-level register write primitive used for programming hardware registers)
  - init (name reused externally — initialization flows cross cluster boundaries)
  - get_iccp_min_license (reads fused or current ICCP min license)
  - set_iccp_min_license (updates ICCP min license state in external manager)
  - write_portid_override (applies per-CCP override to port ID/hardware)
  - FOREACH_BIT (utility macro/function for iterating CCP mask bits)
  - set_pcu_misc_config_epb_peci_override_enable (controls PECI override via PCU misc config)
  - get_pcu_misc_config_epb_peci_override_enable (reads current PECI override enable)
  - get_hard_turbo_disable (reads a fused/hardware bit that may block turbo modes)
  - Any FIVRPLL register access primitives (read/write) — used by SSC read/write handlers

- External callers into this cluster:
  - parse_interface_fields (declared entry; may be called from platform mailbox delivery code)
  - init (header-declared init entry)
  - mailbox_fp_handler (legacy entry point)
  - run_external_mailbox_command (primary entry used by HPM to deliver BIOS mailbox commands)

Notes and Implementation Considerations
- Safety and validation:
  - Commands that change power/performance state validate masks and requested values and apply clipping against guaranteed/per-CCP limits before affecting hardware state.
  - Unsupported commands (e.g., ADR timeouts) return a defined illegal-subcommand / unsupported status rather than attempting partial behavior.
- Compatibility:
  - The cluster retains legacy entry points for compatibility with older mailbox delivery paths, but these are asserted out in the current delivery model (HPM). Consumers should call run_external_mailbox_command instead.
- Observability:
  - When ratio/ICCP overrides change, this cluster signals that a workpoint recalculation is required; the exact notification and recalculation routines live outside this cluster.