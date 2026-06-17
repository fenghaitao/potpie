# Feature: source_pcode_flows_fw_update

## Feature Name
Firmware Update Flow (pcode: fw_update)

## Feature Description
This cluster implements the pcode-side firmware update flow for the device. It coordinates:
- entering an exclusive update mode (halting other flows, saving stats),
- preparing memory and hardware registers so the boot path will download only the intended image(s),
- preserving critical regions across resets (persistent variables, FWU DRAM, telemetry, crashlogs),
- accepting a patch payload from an embedded security engine (ESE) when present,
- issuing a firmware update request to the bootloader/uC and forcing a reset (optionally dumping coverage before jump).

The code ensures updates are performed atomically from the pcode perspective: it avoids redownloading images that must be preserved, configures Built-In Self-Test (BIST) / download masks for DRAM regions, programs memory chunks for the bootloader, and then triggers the reset that causes the actual image download/installation. Some cold-reset helpers are currently unused and assert if invoked.

This flow solves the problem of performing controlled firmware updates on a device where parts of DRAM must survive reset, and where pcode must orchestrate the transition from running firmware to a bootloader-driven image download while keeping telemetry/crashlog data intact.

## Key Functions (no classes)
All filenames and approximate start lines are shown.

- actions_just_prior_kernel (source/pcode/flows/fw_update/fw_update.cpp:34)  
  Finalization steps executed just before the kernel is started during an update. Triggers post-update initialization across flows, sets safe workpoints, clears update progress flags, and performs any last-minute update bookkeeping.

- check_get_patch_from_ese (source/pcode/flows/fw_update/fw_update.cpp:20)  
  Inspects ESE-provided data for a firmware patch request by checking IP_CONTENT_SUBTYPE. If a NULL_ID (0xff) marker is present it consumes the command and causes an update; otherwise it leaves data untouched.

- fw_update_req_tx (source/pcode/flows/fw_update/fw_update.cpp:53)  
  Handles transmitting/processing a firmware update request. Defers updates if PKGS flow is active, checks for patch data from ESE, and triggers the exclusive firmware update mode if an update is to proceed.

- fw_update_exclusive_mode (source/pcode/flows/fw_update/fw_update.cpp:73)  
  Puts the system in exclusive update mode: halts other flows, saves current firmware revision statistics, increments the update counter, and prepares for the update sequence.

- issue_fw_update_req_and_uc_reset (source/pcode/flows/fw_update/fw_update.cpp:110)  
  Orchestrates the final steps to request the bootloader to perform the firmware update and then resets the microcontroller. Marks the system for an FW update reset, programs download memory chunks, halts pcode, and sleeps indefinitely (fail-safe) after initiating reset.

- _jump_to_reset_vector (source/pcode/flows/fw_update/fw_update.cpp:99)  
  Low-level jump into the system reset vector to restart the device. Optionally dumps code-coverage data before jumping if coverage analysis is enabled.

- program_download_for_cold_reset (source/pcode/flows/fw_update/fw_image.cpp:28)  
  (Present but currently unused) Intended to configure MBIST and download mask registers for a cold reset. Currently triggers an assertion if invoked.

- program_download_for_warm_reset (source/pcode/flows/fw_update/fw_image.cpp:42)  
  Prepares registers for a warm reset by computing a mask that preserves the persistent DRAM region and prevents re-downloading the persistent firmware image across the reset.

- program_download_for_fw_update (source/pcode/flows/fw_update/fw_image.cpp:70)  
  Configures hardware registers for the firmware update scenario: preserves persistent and FWU DRAM regions, keeps telemetry and crashlog regions accessible across reset, and prevents certain images from being redownloaded.

- dram_range2bist_mask (source/pcode/flows/fw_update/fw_image.cpp:17)  
  Computes a 32-bit BIST mask for a DRAM range, used to set MBIST/download masks for given start/size constants.

- get_fwu_vars_segment_size (source/pcode/flows/fw_update/fw_image.cpp:153)  
  Uses linker-defined start/end symbols to compute the size (in bytes) of the FWU variables segment. This size is used when programming download masks and preserving variables across reset.

- (Header declarations) program_download_for_warm_reset, program_download_for_cold_reset, program_download_for_fw_update, get_fwu_vars_segment_size (source/pcode/flows/fw_update/fw_image.h:30–35)  
  Prototype declarations for the fw_image helpers and accessor for the FWU variables segment size.

## Local Interactions
This cluster is organized around preparing for and issuing an update request, then forcing the reset. The principal interactions are:

- fw_update_req_tx evaluates incoming update requests and may call:
  - check_get_patch_from_ese (to see whether an ESE-supplied patch is present)
  - fw_update_exclusive_mode (to freeze other activity and prepare for update)

- check_get_patch_from_ese can:
  - invoke actions_just_prior_kernel (to finalize state if it consumes a patch)
  - call fw_update_req_tx and fw_update_exclusive_mode (to drive the update flow)
  - call issue_fw_update_req_and_uc_reset when a patch must be installed immediately

- fw_update_exclusive_mode prepares the system and then hands control to:
  - issue_fw_update_req_and_uc_reset

- issue_fw_update_req_and_uc_reset:
  - computes/reads the FWU variables segment size (get_fwu_vars_segment_size)
  - programs hardware/registers for the download scenario (program_download_for_fw_update)
  - calls check_get_patch_from_ese and fw_update_req_tx as part of handling packaged requests and ESE patches
  - ultimately invokes _jump_to_reset_vector to perform the reset

- get_fwu_vars_segment_size uses dram_range2bist_mask and the program_download_* helpers to determine masks and sizes used by the reset programming helpers.

(approximate call graph)
Note: edges are from the provided intra-cluster call graph. Some flows may have additional implicit interactions (inferred, unverified).

Mermaid sequence diagram (approximate call graph):
```mermaid
sequenceDiagram
  participant Req as fw_update_req_tx
  participant Check as check_get_patch_from_ese
  participant Excl as fw_update_exclusive_mode
  participant Issue as issue_fw_update_req_and_uc_reset
  participant Prog as program_download_for_fw_update
  participant Size as get_fwu_vars_segment_size
  participant Jump as _jump_to_reset_vector
  participant Actions as actions_just_prior_kernel

  Req->>Check: check ESE patch
  Check->>Actions: trigger finalization (in some flows)
  Check->>Req: may re-enter req processing (in some flows)
  Req->>Excl: enter exclusive mode (when permitted)
  Excl->>Issue: hand off to request-and-reset sequence
  Issue->>Size: compute FWU vars size
  Issue->>Prog: program download masks/MBIST for FW update
  Issue->>Check: re-check for ESE patch / coordinate
  Issue->>Req: re-use request handling during prep
  Issue->>Jump: perform reset/jump to reset vector
```

## External Dependencies
What this cluster calls externally (outgoing):
- set_safe_workpoint_for_fw_update_exit — used to set safe operating points when exiting fw-update.
- is_pkgs_in_progress — used to defer fw update when package flow is active.
- get_data64 / set_data64 — registry or shared data APIs used to read/write persistent markers and counters (Registry interactions).
- write — low-level register memory writes used by the program_download_* helpers.
- dump — optional coverage dump invoked by _jump_to_reset_vector (if coverage enabled).
- pre_fw_update_halt — pre-halt steps invoked when entering exclusive mode.
- Registry — persistent storage / config access used by update bookkeeping.
- in_progress, max — utility/flow functions used for status/limits.

What calls into this cluster (incoming):
- program_download_for_warm_reset (entry point listed externally; also provided in this cluster)  
- register_transactions — registration of transaction handlers that may route update requests into fw_update_req_tx/check_get_patch_from_ese.
- in_progress — external watchers that may query whether an FW update is in progress.
- actions_just_prior_kernel — entry point invoked by other clusters just before kernel start to allow fw-update finalization.

(These lists reflect the cross-cluster entry/exit points supplied for this feature. Specific symbol names and APIs are used by the implementation to coordinate with the rest of the pcode system and with the bootloader/uC.)

## Implementation Notes and Behavioral Details
- The flow is designed to preserve several memory regions across reset: persistent variables, FWU variables, telemetry, and crashlogs. This is achieved by constructing BIST/download masks (dram_range2bist_mask) and programming MBIST/download mask registers (program_download_for_fw_update and warm/cold variants).
- get_fwu_vars_segment_size depends on linker-provided symbols to compute the exact bytes to preserve for the FWU variables region.
- program_download_for_cold_reset currently asserts if called — cold-reset path is present but unused in current builds.
- issue_fw_update_req_and_uc_reset halts pcode and then sleeps forever after issuing the reset; this ensures the running firmware does not continue executing after requesting the update.
- _jump_to_reset_vector performs the final control transfer and optionally triggers a coverage dump (guarded by any coverage-config build-time flag).
- check_get_patch_from_ese treats a specific IP_CONTENT_SUBTYPE NULL_ID (0xff) as the marker for a patch present in ESE data and consumes that command to start the update.
- The flow defers updates if the PKGS flow is active, to avoid conflicting update/package operations.

## See Also
- source/pcode/flows/fw_update/fw_update.cpp — main fw update control logic and state transitions.
- source/pcode/flows/fw_update/fw_image.cpp, fw_image.h — hardware/register programming helpers and FWU segment sizing.

If you need a more detailed per-function call sequence, or the exact register/bitfield definitions used by the program_download_* helpers, I can extract those code snippets next.