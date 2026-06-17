Feature: verif_foxcode_fox2_source_common_metadata
==================================================

Feature Name
------------
Common FOX2 metadata processing (verif/foxcode/fox2/source/common_metadata)

Feature Description
-------------------
This feature implements the metadata extraction, normalization and registration logic used by the FOX2 verification infrastructure. It parses pcode/debug definition files and exposes canonical representations of:

- MSGC (Message Controller) registers and descriptors (32-bit and 64-bit).
- Transaction (TX) definitions and boundaries.
- Fuse definitions and constraints.
- GDXC/FOX2 message formats and field metadata.
- Shared register aliases (CRIF mapping) and register "hacks" (manual overrides).

The code resolves pcode constants, handles a variety of numeric literal formats, merges descriptor halves into 64-bit descriptors, enforces uniqueness and consistency (addresses, bit ranges, fuse overlaps), and produces canonical addresses and register descriptors used by downstream tooling (generators, serializers, tests).

This solves the problem of turning heterogeneous pcode/debug inputs into a single, validated, canonical metadata model that other verification and codegen components can rely on.

Key Classes and Functions
-------------------------
Below are the primary functions and notable types used in this cluster. Each entry gives the function and its source location.

- merge_desc64 (verif/foxcode/fox2/source/common_metadata/metadata.cpp:90)  
  Merge high/low 32-bit MSGCDescriptor structures into a single 64-bit descriptor. Combines field maps, access masks and bit masks; validates consistency when merging.

- parse_dbg_file (verif/foxcode/fox2/source/common_metadata/metadata.cpp:163)  
  Parse a debug/pcode file (supports compressed files) and populate the pcode define map and shared registers. Handles multiple numeric formats and label extraction.

- parse_rtl_integer_literal (verif/foxcode/fox2/source/common_metadata/meta_utils.cpp:203)  
  Parse RTL integer literals (width specifiers, hex/binary prefixes) into a 64-bit integer value. Used by many parsers to normalize numeric constants.

- get_pcode_constant (verif/foxcode/fox2/source/common_metadata/metadata.cpp:315)  
  Resolve a pcode constant name against multiple maps; ensure uniqueness and return its value. Throws on ambiguity or missing definitions.

- process_fields (verif/foxcode/fox2/source/common_metadata/metadata.cpp:352)  
  Extract masks, access rules, reset values and sticky-bit configuration for fields within 32-bit or 64-bit registers. Produces per-field metadata used in descriptors.

- init_tx_defs (verif/foxcode/fox2/source/common_metadata/metadata.cpp:510)  
  Initialize transaction definitions by scanning labels with FASTPATH/SLOWLOOP prefixes, resolving start/end LIPs and handling naming conventions.

- init_gdxc_messages_defs (verif/foxcode/fox2/source/common_metadata/metadata.cpp:584)  
  Build GDXC message descriptors from opcode maps: parse fields for each message, compute bit masks and register the descriptors.

- register_msgc_reg (verif/foxcode/fox2/source/common_metadata/metadata.cpp:637)  
  Register an MSGC register: process its fields, masks, reset values; handle 64-bit registers, byte alignment issues and duplicate address conflicts. Creates canonical register entries.

- init_fuse_defs (verif/foxcode/fox2/source/common_metadata/metadata.cpp:961)  
  Parse and validate fuse definitions from pcode: extract LIDs, bit ranges and defaults; ensure uniqueness and no overlapping fuse bits.

- parse_fox2_register_hacks (verif/foxcode/fox2/source/common_metadata/metadata.cpp:1086)  
  Load fox2_register_hacks.txt and apply ADD/DELETE hacks to pcode_define_map. Supports hex, binary and decimal values and updates define maps used elsewhere.

- dbg_fox2_metadata_hack (verif/foxcode/fox2/source/common_metadata/metadata.cpp:1048)  
  Apply/undo FOX2 metadata hacks via entries prefixed with FOX2_METADATA_HACK_. Iterates map entries and executes ADD/DELETE.

- init_msgc_regs_defs (verif/foxcode/fox2/source/common_metadata/metadata.cpp:851)  
  Initialize MSGC register definitions by scanning pcode defines for naming patterns, computing size/address/instance and registering valid registers.

- setup_crif_shared_regs (verif/foxcode/fox2/source/common_metadata/metadata.cpp:1158)  
  Build shared register alias mappings for CRIF units by parsing register definitions, creating alias pairs, counting instances, mapping external IDs and validating group consistency before populating the shared map.

- parse_dbg_file (repeated) — main parser: see above.

- canonize_address (verif/foxcode/fox2/source/common_metadata/metadata.cpp:1391)  
  Normalize an MSGC address key: clear control bits, apply fabric-specific normalizations for extended destination/port segments, ensure canonical address representation for lookups and duplicate detection.

- dbg utilities / descriptor accessors:
  - get_lst_file (verif/foxcode/fox2/source/common_metadata/metadata.h:585) — helper for locating transaction lists, variables and descriptors.

Local Interactions
------------------
This cluster is centered around metadata parsing and normalization. The main internal orchestration revolves around the function set_tx_start_end (not listed above but present in the call graph), which ties together many parsing/serialization and lookup utilities when establishing transaction boundaries. The following call relationships are present in the local call graph (approximate):

(approximate call graph)
sequenceDiagram
    participant set_tx_start_end
    participant parse_dbg_file
    participant process_fields
    participant merge_desc64
    participant init_tx_defs
    participant init_msgc_regs_defs
    participant init_fuse_defs
    participant serialize
    participant GlobalMetadata
    participant get_pcode_constant

    set_tx_start_end->>parse_dbg_file: parse and populate pcode labels
    set_tx_start_end->>init_tx_defs: build transactions from labels
    set_tx_start_end->>process_fields: compute field masks, resets
    set_tx_start_end->>merge_desc64: combine 32-bit halves
    set_tx_start_end->>init_msgc_regs_defs: register MSGC defs
    set_tx_start_end->>init_fuse_defs: register fuse metadata
    set_tx_start_end->>serialize: write out metadata
    set_tx_start_end->>GlobalMetadata: access global storage
    set_tx_start_end->>get_pcode_constant: resolve constants

Notes:
- The diagram focuses on the provided edges showing set_tx_start_end as the orchestrator calling many helpers. Other functions (e.g., register_msgc_reg, setup_crif_shared_regs, parse_fox2_register_hacks, dbg_fox2_metadata_hack) are invoked during initialization flows; their precise callers are inferred from usage patterns (labeled "inferred, unverified").
- merge_desc64 is used wherever two 32-bit descriptor halves are produced (e.g. by the MSGC parsing path) to create canonical 64-bit descriptors.
- process_fields is a core utility used by descriptor/registration routines (init_msgc_regs_defs, register_msgc_reg, init_gdxc_messages_defs) to compute masks/reset values and sticky bits.

External Dependencies
---------------------
What calls into this cluster (external callers):
- weighted_avg
- is_using_extid
- field_values_old_new
- is_64bit_msgc_register_by_name
- get_exe_dir
- init_singleton
- ignorable_by_do_file
- gen_reg_header
- reg_size
- what
- main (cluster visited by two cross-cutting main flows)

What this cluster calls externally:
- weighted_avg (utility)
- address_key (address canonicalization utilities)
- singleton / init (global/singleton initialization)
- POPCNT (population count utility)
- CodeGenerator (downstream codegen)
- rhs / TO_64 / xsrv_create_ruby_files and other external helpers used during serialization or generation.

Important data/maps surfaced across module boundary:
- pcode_define_map (global map of pcode constants)
- Shared register maps/alias lists for CRIF
- MSGCDescriptor / fuse descriptor structures returned to other subsystems
- Serialized metadata outputs used by code generation and tests

Operational Notes and Constraints
-------------------------------
- Numeric parsing: parse_rtl_integer_literal and get_pcode_constant are critical for robust handling of mixed radix and sized literals in pcode/debug inputs. Failures to resolve constants are surfaced as errors.
- 32-bit vs 64-bit: This subsystem explicitly handles both 32-bit and 64-bit MSGC registers. merge_desc64 enforces consistency when combining halves; register_msgc_reg applies alignment and duplicate-address handling.
- Hacks and overrides: parse_fox2_register_hacks and dbg_fox2_metadata_hack allow controlled edits to pcode defines; these are applied early in initialization and can add or remove defines used throughout processing.
- Canonicalization: canonize_address is used to create a single coherent key for registers that may have control bits or fabric-encoded segments; correct normalization is crucial to avoid duplicate/aliasing mistakes.
- Consistency checks: init_fuse_defs and setup_crif_shared_regs perform validations (non-overlapping fuse bits, group consistency) that will abort initialization if violated.

See Also
--------
- verif/foxcode/fox2/source/common_metadata/metadata.cpp — primary implementation.
- verif/foxcode/fox2/source/common_metadata/meta_utils.cpp — numeric / parsing helpers.
- verif/foxcode/fox2/source/common_metadata/metadata.h — public accessor declarations and descriptor typedefs.