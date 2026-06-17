# Key Working Flows

This page documents the three cross-cutting entry-point flows detected in the codebase. Each flow includes the trigger, the main processing stages (input → validation → core → output), the key functions involved (with file and start-line), and an approximate sequence diagram. Call graph steps that were inferred by analysis but not verified against sources are explicitly marked.

Confidence metadata:
- Flow 1: main (verif/foxcode/fox2/source/fox2sim/main/main.cpp:2) — confidence 1.0
- Flow 2: main (verif/foxcode/fox2/source/code_gen/main_gen.cpp:6) — confidence 1.0
- Flow 3: ADD_HPM_OPCODE_HANDLER (source/pcode/hpm/hpm_manager.h:114) — confidence 0.9

--------------------------------------------------------------------------------
Flow 1 — main (verif/foxcode/fox2/source/fox2sim/main/main.cpp:2)
Cluster traversal:
verif_foxcode_fox2_source_fox2sim_main → source_pcode → verif_foxcode_fox2_source_code_gen → verif_foxcode_fox2_source_fox2sim → verif_foxcode_fox2_source_common_metadata → source_pcode_coverage → source_pcode_unit_test_setup → source_pcode_utils

Trigger / Input
- Process start: the top-level program entry point invoked by the OS / test harness.
- Configuration and command-line arguments / environment are expected to be read and propagated into subsystems (implicit in main flows).

Processing Stages
- Input processing
  - Parse command-line arguments and high-level program setup.
  - Establish runtime context for pcode and fox2 simulation.
- Validation
  - Initialize and validate global metadata and configuration required for code generation and simulation.
  - Initialize coverage and unit-test scaffolding where applicable.
- Core
  - Instantiate the CodeGenerator and drive do_code_gen to generate output artifacts (if applicable).
  - Initialize fox2 simulator main routine (fox2_main) to run the simulated workload.
  - Manage global metadata singleton lifecycle (init / serialize).
- Output
  - Serialize metadata and generated artifacts.
  - Clean up runtime subsystems — in particular coverage run-time close functions are invoked.
  - Return process exit code to caller.

Key Functions (ordered by the traversal)
- main (verif/foxcode/fox2/source/fox2sim/main/main.cpp:2) — inferred entry (inferred, unverified)
- main (source/pcode/pcode.cpp:7)
- main (verif/foxcode/fox2/source/code_gen/main_gen.cpp:6) — a second top-level entry used by the codegen build (inferred, unverified)
- fox2_main (verif/foxcode/fox2/source/fox2sim/fox2.cpp:399)
- fox2_main (verif/foxcode/fox2/source/fox2sim/fox2.h:17) — declaration (inferred, unverified)
- CodeGenerator (verif/foxcode/fox2/source/code_gen/code_gen.cpp:365)
- do_code_gen (verif/foxcode/fox2/source/code_gen/code_gen.cpp:465)
- GlobalMetadata (verif/foxcode/fox2/source/common_metadata/metadata.cpp:132)
- init_singleton (verif/foxcode/fox2/source/common_metadata/metadata.cpp:142)
- serialize_singleton (verif/foxcode/fox2/source/common_metadata/metadata.cpp:158)
- do_code_gen (verif/foxcode/fox2/source/common_metadata/metadata.h:521) — header declaration
- init_singleton (verif/foxcode/fox2/source/common_metadata/metadata.h:739) — header declaration
- serialize_singleton (verif/foxcode/fox2/source/common_metadata/metadata.h:744) — header declaration
- close (source/pcode/coverage/bullseye_run_time.cpp:51)
- close (source/pcode/coverage/coverage.cpp:54)

Notes on verification and uncertainties
- Several top-level mains are detected; depending on the build target one `main` will be the canonical entry. The entry at verif/.../fox2sim/main/main.cpp:2 is inferred and should be confirmed by checking that file (marked "(inferred, unverified)").
- Metadata singleton lifecycle calls (init_singleton / serialize_singleton) appear in both .cpp and .h locations — the .h entries are declarations, not implementations.

(approximate) Sequence Diagram
```mermaid
sequenceDiagram
    participant OS
    participant main as main(...)
    participant CodeGen as CodeGenerator
    participant Fox2 as fox2_main
    participant Metadata as GlobalMetadata
    participant Coverage as CoverageRuntime

    OS->>main: start process
    main->>Metadata: init_singleton()
    main->>CodeGen: new CodeGenerator()
    CodeGen->>CodeGen: do_code_gen()
    CodeGen->>Metadata: serialize_singleton()
    main->>Fox2: fox2_main()
    Fox2->>Coverage: (coverage init / use)
    main->>Coverage: close()
    main-->OS: exit
```

--------------------------------------------------------------------------------
Flow 2 — main (verif/foxcode/fox2/source/code_gen/main_gen.cpp:6)
Cluster traversal:
verif_foxcode_fox2_source_code_gen → source_pcode → verif_foxcode_fox2_source_common_metadata → source_pcode_coverage → source_pcode_unit_test_setup → source_pcode_utils

Trigger / Input
- Invoked when the code generation tool is run — typically a dedicated `main_gen` binary used for generating code artifacts from pcode/metadata inputs.
- Inputs: metadata files, pcode descriptions, command-line options for generation.

Processing Stages
- Input processing
  - Read metadata and pcode inputs, parse options for generation.
- Validation
  - Validate metadata and pcode correctness; initialize GlobalMetadata singleton that represents the model used for generation.
- Core
  - Create CodeGenerator and call do_code_gen to produce generated code/artifacts.
  - Unit-test scaffolding and utility initialization may be performed (unit_test_setup, utils).
- Output
  - Serialize updated metadata and generation outputs.
  - Close coverage instrumentation / runtime if attached.
  - Terminate with status reflecting generation success/failure.

Key Functions
- main (verif/foxcode/fox2/source/code_gen/main_gen.cpp:6) — inferred entry (inferred, unverified)
- main (source/pcode/pcode.cpp:7)
- CodeGenerator (verif/foxcode/fox2/source/code_gen/code_gen.cpp:365)
- do_code_gen (verif/foxcode/fox2/source/code_gen/code_gen.cpp:465)
- GlobalMetadata (verif/foxcode/fox2/source/common_metadata/metadata.cpp:132)
- init_singleton (verif/foxcode/fox2/source/common_metadata/metadata.cpp:142)
- serialize_singleton (verif/foxcode/fox2/source/common_metadata/metadata.cpp:158)
- do_code_gen (verif/foxcode/fox2/source/common_metadata/metadata.h:521)
- init_singleton (verif/foxcode/fox2/source/common_metadata/metadata.h:739)
- serialize_singleton (verif/foxcode/fox2/source/common_metadata/metadata.h:744)
- close (source/pcode/coverage/bullseye_run_time.cpp:51)
- close (source/pcode/coverage/coverage.cpp:54)
- close (source/pcode/coverage/coverage.h:22)
- e (source/pcode/unit_test_setup/meta_utils.h:44)
- POPCNT (source/pcode/unit_test_setup/pm_tie.h:104)

Notes on verification and uncertainties
- The `main` in main_gen.cpp is the codegen entry — the analyzer marked it as inferred/unverified; inspect the file to confirm exact invocation behavior.
- Coverage close functions appear in multiple coverage-related files; codegen likely ensures coverage hooks are closed at the end of the run.
- The presence of unit-test utility identifiers (meta_utils.h, pm_tie.h) indicates helper routines used during generation/testing; specific behavior will depend on build-time flags.

(approximate) Sequence Diagram
```mermaid
sequenceDiagram
    participant User
    participant main_gen as main_gen(...)
    participant Metadata as GlobalMetadata
    participant CodeGen as CodeGenerator
    participant UT as UnitTestSetup
    participant Coverage as CoverageRuntime

    User->>main_gen: run codegen (args)
    main_gen->>Metadata: init_singleton()
    main_gen->>CodeGen: CodeGenerator()
    CodeGen->>CodeGen: do_code_gen()
    CodeGen->>UT: use meta_utils / pm_tie functions
    CodeGen->>Metadata: serialize_singleton()
    main_gen->>Coverage: close()
    main_gen-->User: exit (status)
```

--------------------------------------------------------------------------------
Flow 3 — ADD_HPM_OPCODE_HANDLER (source/pcode/hpm/hpm_manager.h:114)
Cluster traversal:
source_pcode_hpm → source_pcode_coverage → source_pcode_crashlog → source_pcode_drivers → source_pcode_drivers_ring → source_pcode_drivers_sa

Trigger / Input
- This flow starts when the HPM (Hardware Performance Monitor / custom opcode) subsystem is initialized or when opcode handlers are registered.
- Triggered likely during pcode HPM manager initialization or driver initialization that registers opcode handlers.

Processing Stages
- Input processing
  - HPM manager macro/function registers opcode handler(s) based on platform-specific configuration.
- Validation
  - Validate registration targets: ensure the opcode identifiers and handler signatures are correct.
  - Possibly ensure relevant drivers and resources are initialized before the handler is used.
- Core
  - Handlers are linked into the opcode dispatch table / HPM subsystem.
  - HPM handlers may interact with coverage instrumentation and crashlog registration (the cluster traversal shows ties to crashlog and coverage).
  - Driver managers (ccp_manager, resource_manager, etc.) register transactions that the handlers may rely on.
- Output
  - A fully registered HPM handler set ready for runtime dispatch.
  - If registration fails, error paths or fallbacks are invoked.

Key Functions / Macros
- ADD_HPM_OPCODE_HANDLER (source/pcode/hpm/hpm_manager.h:114) — macro or inline helper (inferred, unverified)
- init (source/pcode/coverage/libcov-core-small-custom.h:39) — coverage init (inferred, unverified)
- register_transactions (source/pcode/crashlog/crashlog.h:187)
- init (source/pcode/drivers/ccp_config.cpp:336)
- init (source/pcode/drivers/ccp_config.h:82)
- init (source/pcode/drivers/ccp_manager.cpp:49)
- register_transactions (source/pcode/drivers/ccp_manager.cpp:70)
- init (source/pcode/drivers/ccp_manager.h:71)
- register_transactions (source/pcode/drivers/ccp_manager.h:74)
- init (source/pcode/drivers/d2d_resource_manager.h:40)
- register_transactions (source/pcode/drivers/d2d_resource_manager.h:41)
- init (source/pcode/drivers/ese.h:10)
- register_transactions (source/pcode/drivers/resource_manager.cpp:24)
- init (source/pcode/drivers/resource_manager.h:321)
- register_transactions (source/pcode/drivers/resource_manager.h:322)

Notes on verification and uncertainties
- ADD_HPM_OPCODE_HANDLER is defined in a header at the given line; it may be a macro that expands to registration calls. This is inferred and should be inspected directly.
- The traversal shows that HPM handler registration touches coverage initialization and crashlog/driver transaction registration — indicating side-effects or dependency ordering that must be respected at init time.
- Several `init` and `register_transactions` entries are from multiple managers; the exact ordering and dependencies (which init must run first) should be confirmed by reading the implementation files.

(approximate) Sequence Diagram
```mermaid
sequenceDiagram
    participant Init as SystemInit
    participant HPM as HPM_Manager
    participant Coverage as CoverageInit
    participant Crashlog as Crashlog
    participant Drivers as DriverManagers

    Init->>Coverage: init()
    Init->>HPM: ADD_HPM_OPCODE_HANDLER(...)  / HPM init
    HPM->>Crashlog: register_transactions()
    HPM->>Drivers: init() / register_transactions()
    Drivers->>Drivers: resource / ccp / d2d init()
    HPM->>Init: .handlers registered
```

--------------------------------------------------------------------------------
Common guidance and next steps
- Verify inferred entry points: open the files marked "(inferred, unverified)" to confirm whether they are true process entry points or are conditional / alternate mains used only in specific build targets.
- Confirm ordering constraints: especially for Flow 3, ensure the initialization ordering between coverage, crashlog, and driver managers is correct and documented — incorrect ordering can cause missing registrations or runtime faults.
- Add unit/integration tests that exercise the full startup paths:
  - A code-gen integration test exercising main_gen → CodeGenerator → metadata serialization.
  - An end-to-end sim run exercising fox2_main and metadata lifecycle.
  - A boot/init test that asserts HPM opcode handlers are registered and dispatchable.
- If you maintain architecture diagrams, add an init-sequence diagram incorporating GlobalMetadata, CodeGenerator, Coverage, HPM, Crashlog, and DriverManagers shown above.

If you want, I can:
- Extract the exact macro/implementation bodies for the inferred functions (open the marked files) and produce a verified, line-by-line startup ordering.
- Produce a minimal test plan for each flow with files and functions to assert in unit tests.