Feature: verif_foxcode_fox2_source_code_gen
==================================================

Feature Description
-------------------
This feature implements a code-generation toolset used to produce C++ register-wrapper classes and auxiliary source files (and optionally Ruby register/constant bindings) from hardware register metadata. It automates creation of:
- C++ header files containing register constants,
- Per-register C++ wrapper classes (headers, methods, masks, ranges),
- Global routines and field-level accessors (read/write, bit ops, blocking waits),
- Support files for external consumers (Ruby files for register constants and labels).

The generated artifacts are used by verification infrastructure to provide type-safe, readable and efficient access to hardware registers and their fields.

Key Classes and Functions
-------------------------
- WhiteListEntry (verif/foxcode/fox2/source/code_gen/code_gen.cpp:10)  
  struct representing an entry in the register whitelist used to select which registers should have wrappers generated.

- match_any_substring (verif/foxcode/fox2/source/code_gen/code_gen.cpp:45)  
  Helper that checks whether a string contains any substring from a provided list — used for filtering register names against exclusion or selection patterns.

- create_cpp_constants_file (verif/foxcode/fox2/source/code_gen/code_gen.cpp:58)  
  Generates a C++ header file with static constants derived from metadata. Filters out specific names/patterns, formats constants (32-bit or 64-bit hex), and writes them to a file for inclusion by generated wrappers.

- gen_reg_header (verif/foxcode/fox2/source/code_gen/code_gen.cpp:158)  
  Emits the header portion of a generated C++ register wrapper (include guards, class declaration). Produces enumerations for field bit positions (LSB/MSB), ranges, and masks based on the register descriptor.

- gen_reg_global_routines_and_fields (verif/foxcode/fox2/source/code_gen/code_gen.cpp:199)  
  Generates inline C++ routines and field-specific methods for a register: read/write accessors, bit manipulation helpers, masked read/write helpers, and blocking-wait idioms used by verification code.

- gen_reg_footer (verif/foxcode/fox2/source/code_gen/code_gen.cpp:346)  
  Writes the footer of the generated class file (end of class, optional static instance) and finalizes the output stream.

- CodeGenerator (verif/foxcode/fox2/source/code_gen/code_gen.cpp:365)  
  Constructor for the CodeGenerator class. Initializes the target output stream and paths, associates the generator with a register descriptor and target class name, and prepares output folder/file layout.

- gen_reg_msgc (verif/foxcode/fox2/source/code_gen/code_gen.cpp:402)  
  Generates complete C++ wrapper classes for MSGC (message control) descriptors. Handles single-instance vs. arrays, optional external IDs, and coordinates header, routines, and footer generation.

- do_code_gen (verif/foxcode/fox2/source/code_gen/code_gen.cpp:465)  
  Top-level orchestration for code generation. Iterates whitelisted registers, applies filters (including substring matches), generates constant headers, merges/handles 32-bit vs 64-bit descriptors (e.g., PCU_CR special handling), and invokes per-register generation logic. Also triggers optional Ruby file generation.

- xsrv_create_ruby_files (verif/foxcode/fox2/source/code_gen/xsrv_code_gen.cpp:9)  
  Emits Ruby source files that expose register constants, labels, variables and IO/register maps for a specific unit. Produces files for constants, labels, IO registers and other register families by iterating metadata.

- main (verif/foxcode/fox2/source/code_gen/main_gen.cpp:6)  
  Command-line entry point: validates arguments, initializes global metadata (from environment variables), serializes metadata to a binary file (for caching/consumption), creates CodeGenerator(s) and calls do_code_gen to produce generated sources.

Local Interactions
------------------
Primary intra-cluster call relationships (approximate):

- main → CodeGenerator (inferred: construct generators for targets)
- main → do_code_gen
- do_code_gen → match_any_substring
- do_code_gen → create_cpp_constants_file
- do_code_gen → gen_reg_header
- do_code_gen → gen_reg_global_routines_and_fields
- do_code_gen → gen_reg_footer
- do_code_gen → CodeGenerator (constructors to open per-class output)
- do_code_gen → gen_reg_msgc
- do_code_gen → xsrv_create_ruby_files

(approximate call graph)
sequenceDiagram
    participant Main
    participant DoGen
    participant MatchAny as match_any_substring
    participant Consts as create_cpp_constants_file
    participant Header as gen_reg_header
    participant Globals as gen_reg_global_routines_and_fields
    participant Footer as gen_reg_footer
    participant CG as CodeGenerator
    participant MSGC as gen_reg_msgc
    participant Ruby as xsrv_create_ruby_files

    Main->>DoGen: invoke do_code_gen(...)
    Main->>CG: construct CodeGenerator(...) (inferred)
    DoGen->>MatchAny: filter names
    DoGen->>Consts: write constants header
    DoGen->>CG: prepare per-class output
    DoGen->>Header: emit class header
    DoGen->>Globals: emit accessors and field methods
    DoGen->>MSGC: generate MSGC wrappers (when applicable)
    DoGen->>Footer: close class and file
    DoGen->>Ruby: optionally create Ruby bindings

Notes:
- The diagram reflects the call edges supplied by static analysis; some construct/management calls (e.g., CodeGenerator use) are inferred from the code structure.
- gen_reg_msgc encapsulates a full generate sequence (header, routines, footer) for descriptor families and is called by do_code_gen when MSGC descriptors are handled.

External Dependencies
---------------------
This cluster depends on and/or invokes several external utilities and functions (outside this source folder) when generating code or when performing checks:
- c_str (std::string::c_str) — used for C-string conversions in file/path handling.
- MyBaseException — exception type used for error reporting during generation.
- is_using_extid — runtime/config helper to decide external ID usage in generated wrappers.
- POPCNT — utility/helper (likely bit population count) used when analyzing field widths.
- starts_with — string helper used in filters or name checks.
- msgc_reg_address_by_full_name — mapping helper used when producing MSGC register address calculations.
- get_msgc_descriptors_map — metadata access used when enumerating MSGC descriptors.
- _name (likely metadata field accessor) — used to retrieve descriptor/register names.
- is_64bit_msgc_register_by_name — helper used to determine 32-bit vs 64-bit descriptor handling.

External callers into this cluster:
- main (entry point) — invoked to start the generation flow.
- Tools/automation drive do_code_gen or construct CodeGenerator instances to perform generation programmatically.
- Other pieces of the verification toolset may call specific generation helpers (e.g., gen_reg_footer or gen_reg_global_routines_and_fields) when composing specialized outputs (these are effectively public entry points in the generator code).

Key Working Flows
-----------------
1) Typical CLI flow (main):
- main validates CLI args and environment,
- metadata is loaded/initialized and serialized,
- main constructs a CodeGenerator/dispatcher and calls do_code_gen,
- do_code_gen filters the whitelist, creates a constants header, and for each selected register emits a wrapper: gen_reg_header → gen_reg_global_routines_and_fields → gen_reg_footer (or gen_reg_msgc for MSGC types),
- optionally xsrv_create_ruby_files is invoked to produce Ruby-side bindings.

2) Programmatic flow (library-embedded):
- External tooling instantiates CodeGenerator and calls do_code_gen (or individual generator functions) to integrate generation into larger flows (e.g., CI, build-time artifact production). The same subordinate generation functions are used to compose complete files.

Implementation Notes and Constraints
-----------------------------------
- The generator applies name-based filtering (match_any_substring) and pattern exclusions to avoid generating wrappers for blacklisted registers.
- Special handling exists for registers that span 64 bits vs 32 bits (e.g., merging descriptors for PCU_CR or MSGC descriptors) — generators detect and accommodate both shapes.
- Generated code includes inline helpers and optionally a static instance per class to match the conventions used by the verification environment.
- Ruby generation (xsrv_create_ruby_files) provides a convenient bridge for other tools that consume register information in scripting environments.

Relevant source files
---------------------
- verif/foxcode/fox2/source/code_gen/main_gen.cpp
- verif/foxcode/fox2/source/code_gen/code_gen.cpp
- verif/foxcode/fox2/source/code_gen/xsrv_code_gen.cpp

If you want, I can also produce a quick mapping of which registers/types are handled specially (PCU_CR, MSGC, 64-bit descriptors) or extract the set of filename templates and include-guard formats used by CodeGenerator.