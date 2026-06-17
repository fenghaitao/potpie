Feature: source_pcode_drivers
=============================

Feature Description
-------------------
This cluster implements the low-level pcode driver layer responsible for configuring and managing on-die CCP/CPU resources, LUT-based decoding, UCIe mainband initialization and PHY workarounds, and runtime ratio/workpoint resolution used by power/performance management. It contains the code that:

- Configures CCPs (Big/Atom cores), core straps, BIST and per-CCP runtime registers.
- Initializes CCP logical/physical mappings and masks using fuse/strap data.
- Computes and updates resolved performance ratios (P0, Pn, Pm, P1) and safe workpoints.
- Manages LUT dispatch routines used by higher-level opcode handlers.
- Initializes and trains the UCIe mainband and applies PHY/sequence patches.
- Exposes entry points used by resource manager and cross-cluster opcode handlers.

This cluster solves the problem of translating vended fuse/strap and runtime requests into concrete hardware register settings and safe operating points for cores, ring and memory interfaces, and provides hardware workaround sequences required by silicon.

Feature Name
------------
source_pcode_drivers (module::source/pcode/drivers)

Key Classes and Functions
-------------------------
Below are the primary functions and notable utilities in this cluster (citation format: name (file_path:start_line)) and a short description of their role:

- f_LUT_Calc (source/pcode/drivers/lut_pcode.cpp:15)
  - LUT dispatch function used to compute results based on enabled slice masks and slice id. Contains switch-based dispatch for slice masks.
- f_CORE_LUT_Calc (source/pcode/drivers/lut_pcode.cpp:1195)
  - Core-specific LUT dispatch function (similar dispatch pattern, handles core-level LUT slices).
- init (source/pcode/drivers/ccp_config.cpp:336)
  - Initializes CCP configuration: reads topology, applies fuse/strap settings and resolves logical mappings.
- ccp_mask_init (source/pcode/drivers/ccp_config.cpp:102)
  - Builds CCP masks by iterating over physical CCPs, applying fuse disable masks and establishing logical-to-physical maps for Big and Atom.
- FOREACH_BIT (source/pcode/drivers/ccp_config.cpp:130)
  - Helper macro/function used to iterate physical CCPs while populating maps and masks.
- bigcore_configuration (source/pcode/drivers/ccp_manager.cpp:369)
  - Configures hardware registers for a Big Core CCP: hash adjustment, thermal, telemetry and other per-CCP settings.
- core_configuration (source/pcode/drivers/ccp_manager.cpp:550)
  - Configures core straps, resolved modules, kicks off BIST, per-CCP configs and boot ratio handling.
- update_resolved_ratios (source/pcode/drivers/ccp_manager.cpp:1304)
  - Updates resolved performance ratios (P0, Pn, Pm, P1) based on SST PP level, Boost Freq state and reads config registers to update CCP ratios.
- sst_bf_info_1 (source/pcode/drivers/ccp_manager.cpp:1339)
  - Reads SST BF/PP registers and helps update resolved ratios (IA/Ring) based on current PP level.
- sst_bf_info_0 (source/pcode/drivers/ccp_manager.cpp:1340)
  - Complementary SST BF handler for ratio resolution.
- sst_pp_info_0 (source/pcode/drivers/ccp_manager.cpp:1341)
  - SST PP info handler for updating P0/Pn/Pm and resolving per-CCP P1.
- open_mainband_ucie (source/pcode/drivers/ucie.cpp:613)
  - Initializes the UCIe mainband: configures PLLs, downloads fuses, manages V/F ratios for training, and runs mainband bridge training sequences.
- apply_patches_13013466700_D2D0 (source/pcode/drivers/ucie.cpp:264)
  - Applies D2D0 PHY workaround patches for HSD_13013466700 to DATATRAINC/DATATRAINC2/RXDESKEW sequence registers.
- apply_patches_13013466700_D2D1 (source/pcode/drivers/ucie.cpp:340)
  - Applies D2D1 PHY workaround patches and configures parameters for bidirectional/Rx-only instances.
- send_relinquish_request_blocking (source/pcode/drivers/resource_manager.h:265)
  - ResourceManager API declaration used for sleep level requests / resource relinquish handling (public interface into resource management code).

Local Interactions (approximate)
-------------------------------
This cluster contains many interdependent functions for ratio/workpoint resolution and CCP configuration. The central node in the observed call graph is get_is_any_domain_active_grant_cv (not listed above as a source file line here) which dispatches to many internal helpers. The following edges are present in the intra-cluster call graph (verified from provided edges):

(approximate call graph)

Mermaid sequence diagram (approximate):
```mermaid
sequenceDiagram
    participant G as get_is_any_domain_active_grant_cv
    participant CW as compute_workpoint
    participant WC as workpoint_commit_to_hw
    participant HE as handle_ccp_electrical_req
    participant PR as preq_resolve_per_ccp
    participant SD as set_desired_ratio
    participant CS as calc_safe_wp
    participant UR as update_resolved_ratios
    participant IN as initialize_new
    participant URR as update_ccp_ratios_for_reset
    participant RC as recalc_ccp_ratios
    participant ID as get_ccp_id
    participant GP as get_ccp_physical_to_logical
    participant GL as get_ccp_logical_to_physical
    participant FB as FOREACH_BIT
    participant INIT as init
    participant PM1 as get_ccp_pma_pmsb_portid_by_physical_id
    participant PM2 as get_ccp_pma_pmsb_portid
    participant CG as get_core_gpsb_portid
    participant FB1 as get_first_bootable_core

    G->>CW: compute_workpoint
    G->>WC: workpoint_commit_to_hw
    G->>HE: handle_ccp_electrical_req
    G->>PR: preq_resolve_per_ccp
    G->>SD: set_desired_ratio
    G->>CS: calc_safe_wp
    G->>UR: update_resolved_ratios
    G->>IN: initialize_new
    G->>URR: update_ccp_ratios_for_reset
    G->>RC: recalc_ccp_ratios
    G->>ID: get_ccp_id
    G->>FB: FOREACH_BIT
    G->>GP: get_ccp_physical_to_logical
    G->>GL: get_ccp_logical_to_physical
    G->>INIT: init
    G->>PM1: get_ccp_pma_pmsb_portid_by_physical_id
    G->>PM2: get_ccp_pma_pmsb_portid
    G->>CG: get_core_gpsb_portid
    G->>FB1: get_first_bootable_core
```

Notes on local interactions:
- The diagram reflects only the verified call edges supplied. Many internal helper relationships between the functions listed above (for example, how core_configuration calls bigcore_configuration or how init uses ccp_mask_init) are typical and expected but labeled as inferred/unverified unless explicitly listed in the provided edges.
- LUT dispatch routines (f_LUT_Calc / f_CORE_LUT_Calc) are referenced both from within the cluster and are exposed as external entry points (see Entry/Exit Points).

External Dependencies
---------------------
Calls into this cluster (external callers):
- is_ccp_exist
- get_num_of_fuse_enabled_cores
- set_current
- q_chan_start_resource_non_blocking
- f_LUT_Calc (also a public entry)
- get_coremask_by_ccp_id
- get_cbo_logical_mask
- get_type
- get_cdyn_max_level
- get_die_config_bigcore_ccp_mask_with_top_disable

This cluster calls externally:
- get_lp_clos_cdyn_ratio_limits
- get_xtal_freq_in_tenth_mhz
- uint_round
- xtal_to_tsc
- rhs
- is_pending
- f_LUT_Calc (used as an internal dispatch)
- ccp_type
- tstb
- is_hpm_isolation

Cross-cutting flows:
- This cluster is visited by the ADD_HPM_OPCODE_HANDLER cross-cutting flow (it provides LUT handlers and ratio/resolution support used by opcode handling).

Operational considerations
--------------------------
- Safety: ratio/resolution functions (update_resolved_ratios, calc_safe_wp, workpoint_commit_to_hw, etc.) are central to maintaining safe operating points across voltage/frequency domains — changes here must preserve ordering and validation to avoid unsafe hardware states.
- Hardware workarounds: apply_patches_* and open_mainband_ucie contain timed sequences and PHY register writes; these are sensitive to silicon stepping and fuse flags (HSD_13013466700 is an example condition used by patches).
- Mapping and masking: init and ccp_mask_init derive logical-to-physical maps and masks from fuses/straps. Mistakes here affect core enumeration and all subsequent per-CCP configuration.

See also
--------
- source/pcode/drivers/lut_pcode.cpp
- source/pcode/drivers/ccp_config.cpp
- source/pcode/drivers/ccp_manager.cpp
- source/pcode/drivers/ucie.cpp
- source/pcode/drivers/resource_manager.h

If you need, I can expand the call graph with inferred internal calls (marked accordingly), extract more precise function summaries from the source, or produce a dependency map for a specific flow (e.g., CCP boot vs runtime workpoint updates).