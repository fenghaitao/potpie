Feature: source_pcode
=====================

Feature Name
------------
Firmware boot & pre-kernel platform code (source_pcode)

Feature Description
-------------------
This cluster contains the platform / pre-kernel entry logic for the firmware — the procedure that sets up the microcontroller and runtime environment, runs reset and initialization phases, prepares any pre-kernel firmware-update actions, then hands off control to the runtime scheduler. It also provides a small runtime safety hook for accidental invocation of C++ pure-virtual functions.

The feature solves the problem of reliably bringing the device from reset to a known, initialized state and then transferring control to the scheduler kernel. It ensures that failures caused by accidental pure-virtual calls are trapped and reported through the project assertion mechanism.

Key Classes and Functions
-------------------------
- main (source/pcode/pcode.cpp:7)  
  The main entry point for the firmware. Responsibilities (as implemented here) include:
  - initialize the microcontroller and board-level hardware,
  - execute reset phases,
  - initialize scheduler flows,
  - perform any firmware actions that must happen just prior to starting the kernel (for example, firmware update handshakes or safe-mode checks),
  - finally start the scheduler and never return.

- __cxa_pure_virtual (source/pcode/pcode.cpp:33)  
  C linkage function invoked if a pure virtual method is called at runtime. Implemented as:
    extern "C" void __cxa_pure_virtual() { RASSERT(false, 0xAABBCCDD); }
  This traps illegal pure-virtual calls and delegates to the project's assertion handler (RASSERT) with a fixed error code so that the failure is diagnosed consistently.

Local Interactions
------------------
This cluster is small and contains two functions. The provided intra-cluster call graph indicates one directed relationship:

- __cxa_pure_virtual → main

(approximate call graph)
Note: Only the call relationship(s) present in the supplied intra-cluster data are asserted below; other relationships are marked as inferred and unverified.

Mermaid-style sequence (approximate call graph)
sequenceDiagram
    participant pure as __cxa_pure_virtual (pcode.cpp:33)
    participant main as main (pcode.cpp:7)
    pure->>main: (as provided) calls

Interpretation:
- main is the canonical entry point for this cluster and orchestrates boot/reset/initialization and the scheduler startup.
- __cxa_pure_virtual exists as the pure-virtual trap. Per the provided intra-cluster edge it is shown calling main; in typical C++ runtime usage __cxa_pure_virtual is the handler for illegal calls and will be invoked by the language runtime when a pure-virtual call occurs. In this codebase it is implemented to forward to the project's assertion mechanism (RASSERT). The provided edge indicates __cxa_pure_virtual → main within the cluster dataset; any additional relationships between main and __cxa_pure_virtual are inferred/unchecked by this summary.

External Dependencies
---------------------
What this cluster calls (external symbols it relies on):
- init (external) — board / MCU initialization helper invoked by main (inferred purpose).
- reset (external) — reset-phase sequencing helper invoked by main (inferred purpose).
- init_all_flows (external) — initializes scheduler flows/state (invoked by main).
- actions_just_prior_kernel (external) — actions to perform immediately before handing control to the kernel (invoked by main).
- execute (external) — likely the kernel entry / boot execution function (invoked by main).
- sched_main_never_returns (external) — scheduler main function that never returns (invoked by main).
- RASSERT (external) — runtime assertion / fault reporting helper (called from __cxa_pure_virtual and possibly elsewhere).

What calls into this cluster:
- main (external caller) — the cluster is visited by cross-cutting flow(s) named 'main' (the dataset lists main as the external caller into this cluster). Practically, main is the primary externally visible entry point defined by this cluster.

Cross-cutting Flows
-------------------
- The cluster is visited by three cross-cutting flows named "main" (per the call-flow data). The primary flow described by the cluster is the firmware main flow: initialize hardware and runtime, run reset/init phases, perform pre-kernel actions, and start the scheduler (never returns).

Notes and Observations
----------------------
- The presence of __cxa_pure_virtual implementing a direct RASSERT call indicates the codebase prefers to fail fast and record a distinct error code on illegal pure-virtual calls rather than attempting undefined recovery.
- main delegates most platform-specific tasks (init/reset/actions_init/scheduler start) to external helpers. This keeps the pcode module as the high-level sequencer for boot rather than containing low-level hardware details.
- The intra-cluster edge showing __cxa_pure_virtual → main should be interpreted cautiously: in typical execution a pure-virtual call would invoke __cxa_pure_virtual as a handler; here that handler calls RASSERT. The provided edges may reflect analysis artifacts; verify by inspecting the source if precise call directions are critical.