Feature Name
- FuseContainer / Fuse management for fox2sim

Feature Description
- This feature implements a simulated fuse storage and management backend (FuseContainer) for the fox2sim environment. It provides:
  - Initialization of fuse values (including bulk initialization from debug metadata defaults).
  - Read and write of fuse values that map to multiple physical CR32 registers and arbitrary bit ranges.
  - Safe accessors that return default values when a fuse is not present, and floating-point decoding of stored values using fuse precision descriptors.
  - Utilities to dump all fuse data to a file (raw values, decoded floating-point values and units).
  - A singleton pattern for a single global FuseContainer instance and controlled access to physical fuse registers.
- Problem solved: hides the complexity of mapping logical fuse names/values to the underlying multi-CR32 physical registers and bit fields, enforces configuration-lock checks, and centralizes fuse initialization, read/write, and export functionality for verification and simulation flows.

Key Classes and Functions
- FuseContainer (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:17)
  - Declares the public/private interface for fuse management: initialization, read/write, safe retrieval, floating-point decoding, dump, and physical register access.
- init_fuses_defaults (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:17)
  - Public method to initialize the fuse store with defaults.
- read_fuse (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:22)
  - Declaration for reading fuse values (raw 64-bit) and variants.
- write_fuse (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:23)
  - Declaration for writing fuse values (raw 64-bit) and related helpers.
- get_fuse (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:28)
  - Returns a logical fuse value (raw 64-bit) by name.
- get_fuse_safe (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:29)
  - Safe accessor returning a provided default if the fuse is missing.
- get_fp_fuse (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:30)
  - Returns a fuse value decoded as a floating-point using the fuse precision descriptor.
- set_fuse (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:31)
  - Sets a logical fuse value and propagates it to the physical registers.
- dump_fuses (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:36)
  - Exports all fuse information to a file.
- dump_fuses (implementation) (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.cpp:53)
  - Implementation that writes raw values, decoded precision values and units to the specified file.
- init_fuses_defaults_from_dbg (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.cpp:32)
  - Reads debug metadata descriptors and writes each fuse default into the simulated registers.
- read_fuse (implementation) (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.cpp:100)
  - Implementation that composes a 64-bit logical fuse value from multiple CR32 registers and bit ranges, enforcing configuration-lock checks.
- write_fuse (implementation) (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.cpp:120)
  - Implementation that splits a 64-bit value across CR32 registers according to the fuse descriptor layout, validates value ranges and lock state.
- get_instance (declaration) (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.h:43)
  - Singleton accessor declaration.
- get_instance (implementation) (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.cpp:12)
  - Lazily constructs and returns the single FuseContainer instance.
- get_fp_fuse (implementation) (verif/foxcode/fox2/source/fox2sim/fuses/fuse_container.cpp:146)
  - Decodes a stored raw 64-bit fuse into a floating-point value using precision descriptors.

Local Interactions
- High-level call relationships (observed in the intra-cluster call graph):
  - send_fuse_to_pcode → init
  - send_fuse_to_pcode → fuse_puller_emu_fiber
  - send_fuse_to_pcode → get_instance
  - send_fuse_to_pcode → obtain_physical_fuse_cr32_reg
  - init_fuses_defaults_from_dbg → get_instance
  - init_fuses_defaults_from_dbg → init_fuses_defaults
  - init_fuses_defaults_from_dbg → dump_fuses
  - init_fuses_defaults_from_dbg → obtain_physical_fuse_cr32_reg
  - init_fuses_defaults_from_dbg → read_fuse
  - init_fuses_defaults_from_dbg → write_fuse
  - init_fuses_defaults_from_dbg → get_fuse / get_fuse_safe / get_fp_fuse
  - set_fuse → init_fuses_defaults_from_dbg
  - set_fuse → obtain_physical_fuse_cr32_reg
  - set_fuse → read_fuse
  - set_fuse → write_fuse
  - set_fuse → get_fuse
- Approximate sequence diagram (approximate call graph)
  - Note: relationships in the diagram are taken from the analyzed call edges. Some labels are marked "(inferred, unverified)" where the sourcecaller/recipient is present in the cluster but exact call path was not explicit in the provided edges.

(approximate call graph)
sequenceDiagram
  participant Sender as send_fuse_to_pcode
  participant Init as init
  participant Puller as fuse_puller_emu_fiber
  participant Inst as get_instance
  participant Obtain as obtain_physical_fuse_cr32_reg
  participant InitDbg as init_fuses_defaults_from_dbg
  participant InitDefaults as init_fuses_defaults
  participant Read as read_fuse
  participant Write as write_fuse
  participant Dump as dump_fuses
  participant Get as get_fuse

  Sender->>Init: call init
  Sender->>Puller: call fuse_puller_emu_fiber
  Sender->>Inst: call get_instance
  Sender->>Obtain: call obtain_physical_fuse_cr32_reg

  InitDbg->>Inst: call get_instance
  InitDbg->>InitDefaults: call init_fuses_defaults
  InitDbg->>Dump: call dump_fuses
  InitDbg->>Obtain: call obtain_physical_fuse_cr32_reg
  InitDbg->>Read: call read_fuse
  InitDbg->>Write: call write_fuse
  InitDbg->>Get: call get_fuse
  InitDbg->>Get: call get_fuse_safe
  InitDbg->>Get: call get_fp_fuse

  Set_fuse->>InitDbg: call init_fuses_defaults_from_dbg
  Set_fuse->>Obtain: call obtain_physical_fuse_cr32_reg
  Set_fuse->>Read: call read_fuse
  Set_fuse->>Write: call write_fuse
  Set_fuse->>Get: call get_fuse

- Textual summary:
  - send_fuse_to_pcode acts as an entry point to start initialization and to push individual fuses into pcode paths; it obtains the singleton and may access physical registers.
  - init_fuses_defaults_from_dbg iterates debug metadata, calling the instance initializer, per-fuse read/write logic, and dump utilities to populate the simulated hardware state.
  - set_fuse uses the same read/write/physical register helpers and can trigger re-initialization from debug defaults in some flows.

External Dependencies
- External functions/constructs called by this cluster:
  - c_str, operator (string conversions; used when composing filenames or keys) (external std utilities)
  - MyBaseException (error handling)
  - POPCNT, TO_64, lsb_cr32, num_crs32, VERIFY_THAT (utility macros/helpers used during range checks, bit manipulations, validations)
  - init (external initializer entry used by sender code)
  - obtain_physical_fuse_cr32_reg (physical register accessor used by code that maps logical fuse fields to CR32 registers)
- Entry points (external callers into this cluster):
  - set_fuse — external tests or harness can set a fuse value.
  - get_fuse_safe — external code requests a fuse with a default fallback.
  - init_fuses_defaults — external initialization requests.
  - init — bootstrap/initialization code calls into fuse logic (via send_fuse_to_pcode).
  - get_fuse — fetch raw fuse values by name.
  - get_fp_fuse — fetch decoded floating-point fuse values.
  - dump_fuses — ask the cluster to export current fuse state.
  - read_fuse — read raw fuse from simulated hardware.
  - get_instance — global access to the FuseContainer singleton.
- Callers from this cluster to external code:
  - The implementation relies on helpers such as TO_64 and POPCNT to prepare values and validate ranges, and on obtain_physical_fuse_cr32_reg to map logical fuse fields to physical CR32 registers.

Notes and Implementation Details
- Fuse values are treated as up to 64-bit logical fields but may be stored across multiple CR32 registers. read_fuse composes the full logical value by shifting and masking per-descriptor lsb/width info; write_fuse splits and writes the correct bits into the corresponding CR32 registers.
- Configuration lock checks are enforced during reads/writes to prevent modifications when the hardware state indicates such locks.
- Floating-point access (get_fp_fuse) decodes stored raw integer values using precision descriptors attached to fuse metadata to return human-meaningful engineering units in dumps.
- Singleton pattern prevents multiple in-memory instances; copy/assignment are disabled to preserve single authoritative fuse state.

If you need a quick cheat-sheet (function → responsibility), indicate and I will produce a compact mapping.