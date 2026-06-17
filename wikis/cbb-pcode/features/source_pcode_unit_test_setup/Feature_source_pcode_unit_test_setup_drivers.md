Feature Name
- source_pcode_unit_test_setup_drivers — Unit-test driver shims for SVID and IP sleep/rv resource management

Feature Description
- This cluster provides lightweight, mock driver implementations and helpers used by unit tests to simulate:
  - an SVID (Serial Voltage ID) interface (voltage↔VID translation, issuing SVID commands, read/write of SVID registers and basic error handling),
  - an IP sleep-level / RV (request vector) resource manager front-end used by power-management tests that need to set/clear/commit sleep-level requests without real hardware.
- The feature solves the problem of exercising p-code and higher-level logic in tests without depending on real hardware: it models register access semantics, command flow and state checks and exposes a small API surface that tests and other code can call into to emulate hardware behavior and validate p-code logic.

Key Classes and Functions
- v_to_vid_with_offset (source/pcode/unit_test_setup/drivers/svid_interface.h:180)
  - Mock implementation to convert a voltage value (with an offset) into a corresponding VID code. Used by tests that expect deterministic VID computation.
- vid_to_v_with_offset (source/pcode/unit_test_setup/drivers/svid_interface.h:184)
  - Mock implementation to convert a VID code back to a voltage (taking an offset into account). Complements v_to_vid_with_offset for round‑trip verification in tests.
- issue_command (source/pcode/unit_test_setup/drivers/svid_interface.h:191)
  - Emulates issuing an SVID command to the (mock) hardware, tracking command status and return semantics that higher-level code expects when interacting with an SVID controller.
- is_free (source/pcode/unit_test_setup/drivers/svid_interface.h:198)
  - Checks whether the mock SVID interface is free/busy and responds to status queries. Helps tests simulate contention and error paths.
- write_register (source/pcode/unit_test_setup/drivers/svid_interface.h:205)
  - Mock write to an SVID register. Includes behavior for write success/failure and a constant for read error handling.
- read_register (source/pcode/unit_test_setup/drivers/svid_interface.h:215)
  - Wrapper around the mock SVID register read path. Internally delegates to the conversion and command helpers above to produce a read value and handles error conditions.
- set_rv (source/pcode/unit_test_setup/drivers/resource_manager.h:292)
  - IPSleepLevelReqHandler::set_rv — set RV (request vector) bits for an IP. Part of the IPSleepLevelReqHandler helper API to manipulate sleep-level request masks in tests.
- clr_rv (source/pcode/unit_test_setup/drivers/resource_manager.h:293)
  - IPSleepLevelReqHandler::clr_rv — clear RV bits for an IP.
- init_rv (source/pcode/unit_test_setup/drivers/resource_manager.h:294)
  - IPSleepLevelReqHandler::init_rv — initialize request masks and synchronize with mocked hardware state.
- update_tv_cv (source/pcode/unit_test_setup/drivers/resource_manager.h:295)
  - IPSleepLevelReqHandler::update_tv_cv — update TV/CV (other request masks) related state for an IP.
- is_pending (source/pcode/unit_test_setup/drivers/resource_manager.h:297)
  - IPSleepLevelReqHandler::is_pending — check whether a commit is pending for an IP (non-blocking check).
- wait_for_idle (source/pcode/unit_test_setup/drivers/resource_manager.h:298)
  - IPSleepLevelReqHandler::wait_for_idle — blocking wait until mock hardware reports idle, used to simulate synchronization.
- commit_non_blocking (source/pcode/unit_test_setup/drivers/resource_manager.h:302)
  - IPSleepLevelReqHandler::commit_non_blocking — start a non-blocking commit of pending request masks to the (mock) hardware.
- set_force_send (source/pcode/unit_test_setup/drivers/resource_manager.h:304)
  - IPSleepLevelReqHandler::set_force_send — mark that the next commit must be forced (bypass coalescing).
- commit_rv (source/pcode/unit_test_setup/drivers/cep.h:29)
  - pure-virtual declaration consumed by parts of this cluster and implemented elsewhere; indicates an external commit point for RV changes.

Local Interactions
- The SVID register read path is implemented by layering small helper functions. The primary local call relationships (approximate) are:
  - read_register → v_to_vid_with_offset
  - read_register → vid_to_v_with_offset
  - read_register → issue_command
  - read_register → is_free
  - read_register → write_register

- The test helper for CEP/is-enabled checks interacts with commit and workpoint paths (inferred from call graph snippets):
  - is_cep_enabled → set_workpoint (inferred, unverified)
  - is_cep_enabled → commit_rv (explicit)
  - is_cep_enabled → get_beta (inferred, unverified)
  - is_cep_enabled → resolve_is_enabled (inferred, unverified)

(approximate call graph)
Note: the diagram only shows call edges that are present in the provided intra-cluster edges; some caller nodes are shown as "(inferred, unverified)" where the relationship was suggested but not fully specified in the input.

sequenceDiagram
    participant Read as read_register
    participant VtoVID as v_to_vid_with_offset
    participant VIDtoV as vid_to_v_with_offset
    participant Issue as issue_command
    participant Free as is_free
    participant Write as write_register

    Read->>VtoVID: convert voltage→VID (uses offset)
    Read->>VIDtoV: convert VID→voltage (uses offset)
    Read->>Issue: issue SVID command for access
    Read->>Free: check interface free/busy
    Read->>Write: perform register write/read

    %% is_cep_enabled path (inferred)
    participant CEP as is_cep_enabled
    participant SWP as set_workpoint
    participant CRV as commit_rv
    participant RES as resolve_is_enabled

    CEP->>SWP: (inferred) set workpoint
    CEP->>CRV: commit RV (explicit)
    CEP->>RES: (inferred) resolve enabled state

External Dependencies
- External callers into this cluster (entry points used by other clusters/tests):
  - wait_for_idle
  - set_rv
  - commit_rv
  - init_rv
  - set_workpoint
  - resolve_is_enabled
  - update_tv_cv
  - clr_rv
  - is_pending
  - set_force_send

- Calls this cluster makes externally (things it expects to exist outside this module in the larger system/test framework):
  - commit_rv (the cluster itself calls out to commit routines possibly implemented elsewhere)
  - get_reg (register access helpers)
  - MOCK_METHOD (unit-test mocking framework utilities)
  - voltage (voltage helpers / definitions)
  - resolve_is_enabled (policy/enable resolution helper)
  - gt, set_ps, ia, offset (various helpers/params used for VID/voltage computation and test configuration)

Notes and Usage
- This cluster is intended for unit-test setup only — the implementations are deterministic shims, not production drivers.
- Tests that exercise p-code conversion, SVID command flows, or RV/TV/CV request handling should use the public helpers in this cluster to set up simulated hardware state, induce busy/error cases and validate commit/wait behaviors.
- The modular helper functions (v_to_vid_with_offset, vid_to_v_with_offset, issue_command, etc.) keep individual behaviors small and easy to override in tests when more specific simulation is required.