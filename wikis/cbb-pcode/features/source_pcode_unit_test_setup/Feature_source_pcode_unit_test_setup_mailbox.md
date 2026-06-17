Feature Name
- source_pcode_unit_test_setup_mailbox — Mailbox unit-test setup / handler framework for PCode

Feature Description
- This cluster implements a lightweight mailbox handler framework used by PCode unit tests. It provides:
  - a CommandHandler functor that can be bound to command routines and invoked against Mailbox instances;
  - a Mailbox base type and helper plumbing for registering handler tables and basic mailbox register configuration;
  - stubs and platform-specific helpers used by the unit-test environment (for example, undervolt protection reporting).
- The implementation is intentionally minimal: many APIs are shallow or stubbed so unit tests can exercise higher-level mailbox dispatch and command validation logic without requiring full platform hardware. It centralizes command routine binding and handler initialization so test code can plug in specific mailbox behaviors.

Key Classes and Functions
- CommandHandler (source/pcode/unit_test_setup/mailbox/mailbox.h:57)
  - struct Command { ... } and the CommandHandler type that stores a callable command routine.
- command_routine (source/pcode/unit_test_setup/mailbox/mailbox.h:74)
  - Constructor for the CommandHandler that initializes the internal function pointer to a provided handler routine.
- operator (CommandHandler::operator()) (source/pcode/unit_test_setup/mailbox/mailbox.h:76)
  - Overloaded function-call operator that invokes the stored command routine on a Mailbox instance when set; otherwise returns a default behavior.
- init_handler_data (source/pcode/unit_test_setup/mailbox/mailbox.h:172)
  - Initializes handler data structures for command processing. Currently a stub that accepts handler tables and configuration but performs no runtime actions in the unit-test harness.
- parse_interface_fields (source/pcode/unit_test_setup/mailbox/mailbox.h:121)
  - Virtual hook to allow parsing of command/interface specific fields. Default is empty.
- illegal_subcmd (source/pcode/unit_test_setup/mailbox/mailbox.h:133)
  - Virtual method to handle illegal subcommand scenarios. Returns a specific error code (used by tests to verify error handling).
- illegal_cmd (source/pcode/unit_test_setup/mailbox/mailbox.h:134)
  - Virtual method to handle illegal/unknown command scenarios. Returns a specific error code.
- Mailbox (source/pcode/unit_test_setup/mailbox/mailbox.h:108)
  - Base mailbox interface type used by test handlers. Declared with a virtual destructor and member fields configured during init (see data1_reg, per_ccp_instances, etc.).
- data1_reg (source/pcode/unit_test_setup/mailbox/mailbox.h:100)
  - Member initialization point for the data1 register address (present in Mailbox derived types); shown as a constructor initializer in the header.
- per_ccp_instances (source/pcode/unit_test_setup/mailbox/mailbox.h:102)
  - Flag/member that tracks whether handlers are per-CCP (per compute complex partition) or global.
- ptpcbclk_io_header (source/pcode/unit_test_setup/mailbox/mailbox.h:104)
  - Header field used by certain mailbox/IO control interfaces; default-initialized in the header.
- ptpcbclk_interface_run_busy_bit (source/pcode/unit_test_setup/mailbox/mailbox.h:105)
  - Busy bit index for PTPCB/CLK interface runs; initialized to -1 by default.
- ptpcbclk_data_run_busy_bit (inferred initialization; referenced by init_handler_data)
  - Busy bit index for PTPCB/CLK data runs (referenced by init_handler_data in call graph).
- BIOSMailBox (source/pcode/unit_test_setup/mailbox/bios_mbx.h:5)
  - Simple struct representing the BIOS-facing mailbox layout used in test scenarios.
- mailbox_fp_handler (source/pcode/unit_test_setup/mailbox/mailbox_handler_interface.h:9)
  - A virtual slot (mailbox_fp_handler) on the handler interface; default is empty.
- get_undervolt_protection_status (source/pcode/unit_test_setup/mailbox/ucode_mbx.h:34)
  - Platform helper that returns the undervolt protection status. For the LNL platform in this codebase it always returns true — undervolt protection is built-in and overclocking is not supported.

Local Interactions
- init_handler_data is the central initializer in this cluster and wires up/queries many of the mailbox internals. It interacts with:
  - command_routine (binds handler functors)
  - CommandHandler::operator() (invokes/validates bound routines)
  - data0_reg / data1_reg / data1_exists (register configuration)
  - per_ccp_instances (handler scoping)
  - restore_interface_reg (interface restore behavior)
  - ptpcbclk_io_header / ptpcbclk_interface_run_busy_bit / ptpcbclk_data_run_busy_bit (PTPCB/CLK interface config)
  - Mailbox (base type used for handler registration)
  - parse_interface_fields (parsing hook)
  - illegal_subcmd / illegal_cmd (error handling paths)
- The unit-test mailbox framework provides handlers through CommandHandler and Mailbox-derived types; operator() and command_routine are the main invocation points into command logic.

(approximate call graph)
Note: Only relationships present in the supplied call edges are asserted; others are labeled "(inferred, unverified)".

```mermaid
sequenceDiagram
    participant Init as init_handler_data()
    participant CmdCtor as command_routine()
    participant CmdOp as CommandHandler::operator()
    participant D0 as data0_reg
    participant D1 as data1_reg
    participant D1E as data1_exists
    participant PCP as per_ccp_instances
    participant Restore as restore_interface_reg
    participant IOH as ptpcbclk_io_header
    participant IRun as ptpcbclk_interface_run_busy_bit
    participant DRun as ptpcbclk_data_run_busy_bit
    participant MB as Mailbox
    participant Parse as parse_interface_fields()
    participant ISub as illegal_subcmd()
    participant ICmd as illegal_cmd()

    Init->>CmdCtor: bind command routine
    Init->>CmdOp: verify/invoke stored operator (inferred, unverified)
    Init->>D0: configure data0_reg
    Init->>D1: configure data1_reg
    Init->>D1E: check data1_exists
    Init->>PCP: set per_ccp_instances
    Init->>Restore: set restore_interface_reg
    Init->>IOH: set ptpcbclk_io_header
    Init->>IRun: set ptpcbclk_interface_run_busy_bit
    Init->>DRun: set ptpcbclk_data_run_busy_bit
    Init->>MB: register/associate Mailbox base
    Init->>Parse: call parse_interface_fields()
    Init->>ISub: configure illegal_subcmd handler
    Init->>ICmd: configure illegal_cmd handler
```

External Dependencies
- What calls into this cluster (external callers / entry points):
  - operator (CommandHandler invocation from outside the cluster)
  - command_routine (constructor / binder usage)
  - restore_interface_reg (configuration entry)
  - per_ccp_instances (configuration query/set)
  - ptpcbclk_io_header (configuration)
  - init_handler_data (entry point used by test harness)
  - data0_reg / data1_reg / data1_exists (register configuration entry points)
  - mailbox_fp_handler (handler interface invoked by higher-level test code)
- What this cluster calls externally (behaviors or hooks it relies on):
  - operator (CommandHandler invocation may call out to user-supplied handlers)
  - restore_interface_reg (may call/validate restore behavior in other modules)
  - complete_with_status (external completion helper used by command implementations) — (inferred, unverified)
  - per_ccp_instances (may query/set handler scoping in other modules)
  - get_production_lock_status (security/lock status helper used by some handlers) — (inferred, unverified)
  - get_bios_cpl_lock_status (BIOS lock helper) — (inferred, unverified)
  - illegal_cmd / illegal_subcmd (error reporting hooks — these are defined in-cluster but may be overridden externally)
  - get_overclocking_lock_status (platform lock status; referenced by higher-level policies) — (inferred, unverified)
  - get_security_lock_status (security lock helper) — (inferred, unverified)

Notes and Implementation Status
- Many functions are intentionally minimal or stubbed to support unit tests:
  - init_handler_data is currently a stub (no runtime actions), but keeps the signature and integration points required by test code.
  - parse_interface_fields is a no-op by default and is intended as an override point in tests.
  - get_undervolt_protection_status always returns true on this platform (LNL) because undervolt protection is built-in and overclocking is not supported in the unit-test configuration.
- The cluster is designed to be extended by test code which supplies concrete command routines via CommandHandler and Mailbox-derived types.