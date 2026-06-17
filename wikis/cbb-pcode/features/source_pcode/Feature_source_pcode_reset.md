Feature Name
- source_pcode_reset — Pcode Reset & Early Bring‑up

Feature Description
- This cluster implements the Pcode reset and early hardware bring‑up sequence for the platform: it prepares fused/board configuration, programs per‑slice and per‑link control registers, applies silicon workarounds, orchestrates multi‑phase reset and clock release, and distributes topology/CPU/fuse state to on‑chip management units (NCU, CCP, CCF, etc.). The code group solves the problem of deterministic and safe hardware initialization across warm/cold resets, multi‑die link bring‑up, and firmware update scenarios while exposing hooks for bypassing or tailoring steps based on platform/fuse state.

Key Classes and Functions
- write_ccf_pnp_perf_crs_updates (source/pcode/reset/ccf_pnp_perf_crs_updates.cpp:4)
  - Writes CCF PnP performance-related configuration / control register updates across CBO slices (cache-box slices). Ensures CCF PnP units get proper perf/config CR values during reset.
- write_d2d_pnp_perf_crs_updates (source/pcode/reset/d2d_pnp_perf_crs_updates.cpp:4)
  - Writes D2D (die‑to‑die) ULA/PHY performance CR updates: configures link control, link packing and PHY parameters used during early link bring‑up.
- execute_phase1b (source/pcode/reset/reset.cpp:189)
  - Implements Phase 1b of the reset recipe: critical early initialization such as fuse download, TPMI register setup, hardware state synchronization required before larger bring‑up tasks.
- execute_phase2 (source/pcode/reset/reset.cpp:246)
  - Implements Phase 2 of the reset recipe: complex hardware bring‑up, IP resets and releases, clock distribution, fuse application, and core initialization orchestration.
- tsc_sync (source/pcode/reset/reset.cpp:546)
  - Synchronizes the platform Time Stamp Counter (TSC) using an external time source / IMH mechanism to align timekeeping early in boot.
- update_reset_recipe (source/pcode/reset/reset.cpp:446)
  - Reads bypass/fuse/boot state and updates the reset recipe, enabling/disabling or reordering reset steps depending on warm/cold reset type and bypass flags.
- io_hvm_reset_config (source/pcode/reset/reset.cpp:468)
  - Maps hardware bypass settings (HVM/IO handshake) to specific reset tasks; computes which initialization tasks should be run or skipped.
- early_reset_patches (source/pcode/reset/reset.cpp:1026)
  - Applies silicon‑revision and platform specific workarounds (clock gating, spare register tweaks, conditional fuse overrides) during early reset.
- deassert_ring_reset (source/pcode/reset/reset.cpp:1309)
  - Handles the ring reset release sequence: applies PLL/PHY/voltage workarounds, manages CCP voltage requests, couples GVFSMs when necessary and completes ring deassertion.
- soft_strap_handshake (source/pcode/reset/reset.cpp:1783)
  - Waits for and validates HPM PARAM_EXCHANGE soft‑strap messages, stores strap data and applies overrides if enabled (soft‑strap exchange with external manager).
- distribute_fuses_and_config_to_ncu (source/pcode/reset/reset.cpp:1903)
  - Distributes fused configuration and topology to NCU(s): programs slice configs, APIC/ownership vectors and MMIO mappings for both sNCU and cNCU classes.
- distribute_resolved_cpu (source/pcode/reset/reset.cpp:1467)
  - Writes resolved CPU configuration (LLC settings, core masks, temperature/turbo targets, C‑state limits) to hardware registers so firmware and hardware share the same CPU topology view.
- update_pp_and_bf_info_1_and_2 (source/pcode/reset/reset.cpp:2316)
  - Updates TPMI/PP/BF registers with CCP configuration across power plane levels: fused module counts, resolved module masks and LLC counts.
- sst_pp_info_1 (source/pcode/reset/reset.cpp:2349)
  - Reads/configures/writes SST PP and BF info registers for one power plane level (populates with CCP data).
- sst_pp_info_2 (source/pcode/reset/reset.cpp:2351)
  - Same as sst_pp_info_1 for the second info register used by the SST/PP/BF protocol.

Local Interactions
- The cluster is organized around a central SST/BF information flow and a multi‑phase reset recipe. A core orchestrator function (referenced in the call graph as sst_bf_info_1) invokes many of the functions above to perform a complete reset/bring‑up. The concrete call relationships available from the intra‑cluster graph are:

(approximate call graph)
- mermaid sequence diagram:
  sequenceDiagram
    participant sst_bf_info_1
    participant write_ccf_pnp_perf_crs_updates
    participant write_d2d_pnp_perf_crs_updates
    participant copy_fw_chksum_version
    participant init_persistent_memory
    participant resolve_reset_type
    participant execute_phase1b
    participant execute_phase2
    participant execute_fw_update_reset
    participant update_reset_recipe
    participant io_hvm_reset_config
    participant tsc_sync
    participant deassert_global_clken_base
    participant reset_tops_inf_pcg
    participant deassert_global_clken_tops
    participant sense_fuses_dfx_agg_reset_tops
    participant check_part_binding
    participant reset_sb_routers_tops
    participant sb_routers_reset_tops
    participant func_reset_gpsb_shafts
    participant func_reset_pmsb_shafts
    participant func_reset_cri_shafts
    participant func_reset_dtf_shafts
    participant deassert_sb_reset_group_a_shafts
    participant deassert_sb_reset_group_b_shafts
    participant set_gpsb_shafts_isolation
    participant set_misc_shafts_isolation
    participant set_pmsb_shafts_isolation
    participant set_cri_shafts_isolation
    participant set_early_misc_shafts_isolation
    participant set_tops_dtf_shafts_isolation

    sst_bf_info_1->>write_ccf_pnp_perf_crs_updates: call
    sst_bf_info_1->>write_d2d_pnp_perf_crs_updates: call
    sst_bf_info_1->>copy_fw_chksum_version: call
    sst_bf_info_1->>init_persistent_memory: call
    sst_bf_info_1->>resolve_reset_type: call
    sst_bf_info_1->>execute_phase1b: call
    sst_bf_info_1->>execute_phase2: call
    sst_bf_info_1->>execute_fw_update_reset: call
    sst_bf_info_1->>update_reset_recipe: call
    sst_bf_info_1->>io_hvm_reset_config: call
    sst_bf_info_1->>tsc_sync: call
    sst_bf_info_1->>deassert_global_clken_base: call
    sst_bf_info_1->>reset_tops_inf_pcg: call
    sst_bf_info_1->>deassert_global_clken_tops: call
    sst_bf_info_1->>sense_fuses_dfx_agg_reset_tops: call
    sst_bf_info_1->>check_part_binding: call
    sst_bf_info_1->>reset_sb_routers_tops: call
    sst_bf_info_1->>sb_routers_reset_tops: call
    sst_bf_info_1->>func_reset_gpsb_shafts: call
    sst_bf_info_1->>func_reset_pmsb_shafts: call
    sst_bf_info_1->>func_reset_cri_shafts: call
    sst_bf_info_1->>func_reset_dtf_shafts: call
    sst_bf_info_1->>deassert_sb_reset_group_a_shafts: call
    sst_bf_info_1->>deassert_sb_reset_group_b_shafts: call
    sst_bf_info_1->>set_gpsb_shafts_isolation: call
    sst_bf_info_1->>set_misc_shafts_isolation: call
    sst_bf_info_1->>set_pmsb_shafts_isolation: call
    sst_bf_info_1->>set_cri_shafts_isolation: call
    sst_bf_info_1->>set_early_misc_shafts_isolation: call
    sst_bf_info_1->>set_tops_dtf_shafts_isolation: call

- Notes on the local graph:
  - The orchestrator node sst_bf_info_1 (named in the project call graph) is the primary caller of many reset and configuration helpers (edges listed above). Those edges are taken verbatim from the intra‑cluster call edge list.
  - Functions such as write_ccf_pnp_perf_crs_updates and write_d2d_pnp_perf_crs_updates are used by SST/BF info routines to program per‑slice and inter‑die link CRs.
  - execute_phase1b and execute_phase2 represent sequential phases in the reset recipe and are invoked by higher level orchestrators.

External Dependencies
- Callers into this cluster (external entry points):
  - execute — high level execution harness that triggers Pcode reset handling.
  - enable_debug_capabilities_base — may request reset state needed for debug enabling.
  - get_is_planar, clr_unblock, is_top_enabled — platform/query helpers that gate some init steps.
  - set_cri_shafts_isolation, set_early_misc_shafts_isolation — external coordination for shaft isolation policies.
  - FOREACH_BIT, open_mainband_ucie, block_punit_pmsb — utility or platform services that interact with reset flows.
  - (These are the observed external callers that invoke reset cluster functionality.)

- Calls made by this cluster to external modules / services:
  - cold_reset — issue platform cold reset when reset recipe or FW update requires full reset.
  - get_xtal_freq_in_tenth_mhz — obtain crystal frequency for clock / TSC calculations.
  - llc_init_arrays — initialize LLC arrays during memory/LLC setup.
  - get_num_of_fuse_enabled_cores, get_coremask_by_ccp_id — query fused core counts and masks to build CPU topology.
  - get_cbo_logical_mask — map CBO/Ccbox logical slices.
  - q_chan_start_resource_non_blocking, accept_no_wait — asynchronous resource/channel startup used during bring‑up.
  - uint_round, TO_64 — arithmetic/bit helpers used in register programming.
  - (These are the observed external dependencies used to query platform/fuse state, control external resets, and start resources.)

How this feature fits into the system
- This cluster provides the deterministic hardware initialization and reset sequencing logic pcode uses to reach a consistent hardware state. It is a critical dependency for later subsystems (OS boot, firmware services) because it programs topology, fuse state, and early performance/PHY control registers used by interconnects and CPUs.

If you need a focused mapping (for example: which function programs CCP TPMI registers, or exactly where per‑slice CCF CRs are written) point to the individual function files (reset.cpp, ccf_pnp_perf_crs_updates.cpp, d2d_pnp_perf_crs_updates.cpp) for register‑level comments and layout.