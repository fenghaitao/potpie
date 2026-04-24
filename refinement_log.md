## Iteration 1 — Tighten hardware keyword extraction

**Root causes identified**
- LLM prompt allowed generic or non-hardware terms (e.g., 'register', 'side effect', 'Simics', 'DML') to be included as keywords, leading to inaccurate or irrelevant keyword lists.
- Instructions did not explicitly forbid inclusion of the register's own name, variable names, or function names as keywords.
- The prompt did not emphasize that only hardware concepts directly relevant to the register's function should be included.

**Changes made**
- Edited `_single_chunk_prompt` (lines 331–338): Clarified keyword instructions to explicitly forbid generic terms, the register's own name, variable names, and function names; emphasized only hardware concepts/signals/protocols/state machines directly relevant to the register should be included.
- Edited `_map_chunk_prompt` (lines 401–405): Added explicit exclusions and positive guidance for keyword_clues extraction, matching the above.
- Edited `_reduce_prompt` (lines 484–490): Clarified merge/synthesis rules for keywords to exclude generic terms, register name, variable names, and function names; emphasized only hardware concepts/signals/protocols/state machines directly relevant to the register.

**Issues addressed**
- WDOGLOAD / keywords / accuracy
- WDOGCONTROL / keywords / accuracy
- WDOGLOCK / keywords / accuracy
- WDOGINTCLR / keywords / accuracy
- WDOGITCR / keywords / accuracy
- WDOGITOP / keywords / accuracy
- WDOGMIS / keywords / accuracy

**Expected improvement**
Keyword lists will now only include hardware-relevant concepts, signals, or protocols, eliminating generic or non-hardware terms and improving alignment with hardware/IP-XACT specs.
## Iteration 2 — Eliminate DML internals, hedging, and misscoped access guards

**Root causes identified**

- **Garbled/duplicate keyword fragment in `_single_chunk_prompt`** (original lines 337–340): An orphaned text fragment left over from a previous edit (beginning "or variable names from the code) that best characterize…") appeared verbatim in the keyword prompt, creating confusing and contradictory instructions that degraded keyword quality.
- **Keyword prohibition too narrow across all three prompts**: The existing prohibition listed only 'register', 'side effect', 'Simics', and 'DML', leaving open: other register names, field names from unrelated registers, negative meta-descriptors ('no side effect', 'no write effect', 'lock check'), the register's own name, and OSDML. The 2–5 entry count constraint was not stated as an absolute requirement, allowing 7–10 entry responses.
- **DML/Simics internal identifiers cited as hardware behavior**: Internal function names (`update_interrupt_signal()`, `update_reset_signal()`) and DML object references (`this.val`) were reproduced in `write_effect` / `read_effect` descriptions instead of being translated to their observable hardware meaning (e.g. "the wdogint interrupt output is asserted").
- **Hedging language applied to deterministic code**: The model used "typically", "usually", and "or is not implemented" in contexts where the DML code specifies unconditional behavior (e.g. WDOGINTCLR and WDOGITOP are unambiguously write-only; hedging language introduced false uncertainty).
- **Write-lock guard incorrectly applied to read_effect of read-only registers**: The model associated WDOGLOCK write-guard conditions with reads of read-only peripheral/cell ID registers, implying lock state restricts reads — a behavior not present in the DML code or hardware spec. Absent any write callbacks, lock conditions cannot apply.
- **Missing bidirectional field transition coverage**: For registers like WDOGITCR and WDOGCONTROL, only one transition direction (bit cleared to 0 / exit path) was described; the complementary direction (bit set to 1 / enter path) that also has distinct hardware effects was omitted entirely.
- **Speculative cross-register causality**: The description for WDOGLOAD incorrectly implied that writing that register causes the INTEN bit (in WDOGCONTROL) to transition — an inference not supported by the WDOGLOAD DML code. No explicit guard against cross-register speculation existed.

**Changes made**

1. **`_single_chunk_prompt` — keyword section** (`old` lines 331–340, `new` lines 331–346):  
   Removed the orphaned garbled fragment ("or variable names from the code) that best characterize…"). Replaced the single-line prohibition with an explicit bullet-list exclusion that names: register's own name and other register names, field names from other registers, generic structural terms ('register', 'field', 'bit'), negative meta-descriptors ('no side effect', 'no write effect', 'no read effect', 'side effect', 'lock check', 'passive'), platform/tool names ('Simics', 'DML', 'OSDML'), and DML internal function/variable names. Added hard constraint: "The list MUST contain between 2 and 5 entries — no more, no fewer."

2. **`_single_chunk_prompt` — new ADDITIONAL RULES section** (lines 348–366, inserted before the JSON reply line):  
   Added five new rules applicable to every single-chunk analysis:  
   (a) Prohibition on citing DML internal function names or object references — requires translation to observable hardware meaning.  
   (b) Precision language rule — forbids 'typically', 'usually', 'may', 'in most cases', 'or is not implemented' when the code is deterministic.  
   (c) Access-guard scope rule — write-lock conditions may only appear in `write_effect` if a write-guard check is visible in a write callback; explicitly prohibits applying write-access guards to `read_effect`.  
   (d) Causality derivation rule — cross-register state changes may only be described if the DML code explicitly performs them.  
   (e) Bidirectional field transition rule — both the set-to-1 and cleared-to-0 paths (or all valid encodings) must be documented when DML code shows distinct behavior per direction.

3. **`_map_chunk_prompt` — `keyword_clues` section** (`old` lines 406–410, `new` lines 432–444):  
   Applied the same expanded exclusion bullet-list and mandatory 2–5 entry constraint as in change 1.

4. **`_map_chunk_prompt` — new ADDITIONAL RULES FOR THIS CHUNK section** (lines 446–458, inserted before the JSON reply line):  
   Applied the same four rules (DML internal prohibition, precision language, access-guard scope, causality derivation) to the MAP partial-analysis prompt. The bidirectional field transition rule is covered at REDUCE time.

5. **`_reduce_prompt` — `keywords` rule** (`old` lines 491–495, `new` lines 539–550):  
   Applied the same expanded exclusion bullet-list and mandatory 2–5 entry constraint to the REDUCE synthesis prompt.

6. **`_reduce_prompt` — expanded final rules block** (lines 553–568, appended to the existing rules):  
   Added all five rules from change 2 to the REDUCE prompt so they govern the final synthesised output, not just the MAP chunks.

**Issues addressed**

| Register | Field | Dimension |
|---|---|---|
| WDOGCONTROL | write_effect | coverage |
| WDOGCONTROL | write_effect | coverage (step_value encoding) |
| WDOGCONTROL | keywords | accuracy |
| WDOGLOAD | write_effect | accuracy |
| WDOGLOAD | keywords | accuracy |
| WDOGINTCLR | read_effect | accuracy |
| WDOGINTCLR | keywords | accuracy |
| WDOGMIS | keywords | accuracy |
| WDOGLOCK | keywords | accuracy |
| WDOGITCR | write_effect | coverage |
| WDOGITCR | write_effect | accuracy |
| WDOGITCR | read_effect | accuracy |
| WDOGITCR | keywords | accuracy |
| WDOGITOP | read_effect | accuracy |
| WDOGITOP | keywords | accuracy |
| WDOGPCELLID0 | read_effect | accuracy |
| WDOGPCELLID0 | keywords | accuracy |
| WDOGPCELLID1 | read_effect | accuracy |
| WDOGPCELLID1 | keywords | accuracy |
| WDOGPCELLID2 | read_effect | accuracy |
| WDOGPCELLID2 | keywords | accuracy |
| WDOGPCELLID3 | read_effect | accuracy |
| WDOGPCELLID3 | keywords | accuracy |
| WDOGPERIPHID0 | read_effect | accuracy |
| WDOGPERIPHID0 | keywords | accuracy |
| WDOGPERIPHID1 | read_effect | accuracy |
| WDOGPERIPHID1 | keywords | accuracy |
| WDOGPERIPHID2 | read_effect | accuracy |
| WDOGPERIPHID2 | keywords | accuracy |
| WDOGPERIPHID3 | read_effect | accuracy |
| WDOGPERIPHID4 | read_effect | accuracy |
| WDOGPERIPHID4 | keywords | accuracy |
| _device_level | capability_keywords | accuracy |

**Expected improvement**

On the next run, `write_effect` and `read_effect` descriptions will use only observable hardware terminology (eliminating `update_interrupt_signal()`, `this.val`, and similar simulator internals), keyword lists will be clean 2–5 entry hardware-concept sets with no platform/meta/register-name pollution, read-only registers will no longer show WDOGLOCK-guarded read descriptions, hedging language will disappear from deterministic behaviors, and fields with bidirectional effects (WDOGITCR integration-test mode, WDOGCONTROL RESEN/INTEN) will have both transition directions fully documented.

## Iteration 2 — Fix access-type accuracy, field coverage, keyword quality, and merge deduplication

### Root causes identified

- **RC1 — Misleading sentinel text for access-constrained registers.**  
  `_NO_WRITE` stated "register stores the written value only" and `_NO_READ` stated "register returns its stored value directly". For read-only registers the LLM was instructed to emit the `_NO_WRITE` sentinel verbatim, producing a factually wrong statement that written values are stored. Similarly, write-only registers produced `_NO_READ` implying a defined read return value. Both sentinels needed to be access-neutral.

- **RC2 — Field coverage limited to fields with explicit DML write callbacks.**  
  The write_effect prompt said "For EACH field *with its own write behavior*", meaning any field whose semantics were expressed only in docstrings or template descriptions (e.g. RESEN in WDOGCONTROL) was silently omitted from the description.

- **RC3 — No instruction distinguishing immediate vs deferred write effects.**  
  Nothing in the prompts told the LLM to state that a write *immediately* updates a live hardware counter or signal. For WDOGLOAD, the LLM hedged with "will be used next time" instead of describing the live counter reload that the spec mandates.

- **RC4 — No access-type rule in any prompt.**  
  None of the three prompts instructed the LLM to check for `access = "read_only"` or `access = "write_only"` in DML source or templates and to produce the correspondingly correct write_effect / read_effect text.

- **RC5 — Keyword exclusion list incomplete; no normalization or deduplication guidance.**  
  Software implementation artifacts such as `state-variable` were not explicitly excluded. There was no guidance to use consistent kebab-case or to avoid listing the same concept under two formats (`status flag` / `status-flag`, `read-only` / `read-only-register`). There was also no guidance to capture multi-stage safety mechanisms (two-stage timeout) as keywords.

- **RC6 — Device-level keyword merge did not normalize keyword strings (Python logic bug).**  
  The `arun()` Step 3 merge used exact string equality for `setdefault`, so `'status flag'` and `'status-flag'` both appeared independently as separate `capability_keywords` entries. This is a clear bug: the same hardware concept appeared twice.

---

### Changes made

| Location | What changed | Why it addresses root cause |
|---|---|---|
| `_NO_WRITE` / `_NO_READ` constants (lines 79–80) | Removed "stores the written value only" / "returns its stored value directly" language; replaced with neutral "no write/read callback is implemented" | **RC1** — sentinel text no longer implies defined storage behaviour for access-constrained registers |
| `_single_chunk_prompt` — write_effect field-coverage bullet (≈line 307) | Replaced "For EACH field *with its own write behavior*" with "For EACH named field *visible in the DML code*": adds a branch for fields without explicit callbacks but with documented hardware purpose | **RC2** — RESEN-style fields are now described even without DML write callbacks |
| `_single_chunk_prompt` — keywords exclusion list (≈line 338) | Added `'state-variable'`, `'software-state'`, `'internal-flag'`, `'internal-variable'` to the exclusion list; added kebab-case normalization rule; added cascaded/two-stage mechanism guidance | **RC5** — implementation artifacts excluded; duplicate formats prevented; multi-stage patterns captured |
| `_single_chunk_prompt` — ADDITIONAL RULES (≈line 379) | Added "Register access type" rule (read_only → writes silently discarded; write_only → reads undefined) and "Immediate vs deferred write effects" rule | **RC4 + RC3** |
| `_map_chunk_prompt` — keyword_clues exclusion (≈line 460) | Same artifact exclusion, kebab-case normalization, and cascaded-mechanism guidance as single-chunk | **RC5** (MAP phase) |
| `_map_chunk_prompt` — ADDITIONAL RULES FOR THIS CHUNK (≈line 490) | Added access-type rule and immediate-write-effect rule identical in intent to single-chunk additions | **RC4 + RC3** (MAP phase) |
| `_reduce_prompt` — keywords rule (≈line 581) | Same artifact exclusion, kebab-case normalization, and cascaded-mechanism guidance | **RC5** (REDUCE phase) |
| `_reduce_prompt` — synthesis rules (≈line 618) | Added access-type rule and immediate-write-effect rule | **RC4 + RC3** (REDUCE phase) |
| `arun()` Step 3 keyword merge (≈line 844) | `norm_kw = re.sub(r"\s+", "-", kw.strip().lower())` before `setdefault`; skip empty strings | **RC6** — normalises `'status flag'` → `'status-flag'` so duplicate variants merge into one key |

---

### Issues addressed

| register | field | dimension |
|---|---|---|
| WDOGVALUE | write_effect | accuracy |
| WDOGRIS | write_effect | accuracy |
| WDOGMIS | write_effect | accuracy |
| WDOGPERIPHID0–7 | write_effect | accuracy |
| WDOGPCELLID0–3 | write_effect | accuracy |
| WDOGINTCLR | read_effect | accuracy |
| WDOGITOP | read_effect | accuracy |
| WDOGLOAD | write_effect | accuracy |
| WDOGLOAD | keywords | coverage |
| WDOGINTCLR | keywords | coverage |
| WDOGCONTROL | write_effect | coverage (RESEN field) |
| WDOGCONTROL | keywords | coverage |
| WDOGITCR | write_effect | coverage |
| WDOGLOCK | keywords | coverage |
| _device_level | capability_keywords | accuracy (duplicate 'status flag'/'status-flag', 'read-only'/'read-only-register') |
| _device_level | capability_keywords | accuracy ('state-variable' implementation artifact) |
| _device_level | capability_keywords | coverage (two-stage-timeout, clock-gating) |

---

### Expected improvement

Re-running the tool should eliminate incorrect "stores/returns stored value" text for read-only and write-only registers, produce complete field-level write descriptions for all named fields (including undocumented-callback fields like RESEN), reflect immediate hardware counter reloads accurately, and emit a clean, deduplicated device-level `capability_keywords` list in normalised kebab-case.

---

## Iteration 3 — Stronger guard-in-read, forbidden keywords, field completeness, both-directions, write-only definitiveness

### Root causes identified

- **Spurious write-access guards leaking into `read_effect`** — The previous instruction ("Do NOT apply write-access guards to `read_effect`") was permissive in tone and still resulted in the LLM injecting lock-bit conditions (e.g., `WDOGLOCK != 0x1ACCE551`) into read descriptions for 8 ID/peripheral-ID registers, even though write-lock logic is categorically inapplicable to read operations.
- **Implementation-artifact keywords not excluded firmly enough** — Telling the model "do not include platform or tool names: Simics, DML, OSDML" without stronger emphasis led it to include `"DML"`, `"Simics"`, and `"Simics DML"` as keywords in multiple registers (WDOGLOAD, WDOGITCR).
- **Boolean field both-directions coverage not mandatory** — The soft phrasing "must be described when the DML code shows distinct behavior" allowed the LLM to omit the enter-test-mode (write 1) path for WDOGITCR, documenting only the exit path (write 0).
- **Write-only register `read_effect` hedges instead of being definitive** — The existing rule said read_effect MUST state "undefined or unpredictable data" for write-only registers, but the LLM still hedged with "typically returns the current value or is not implemented" for WDOGITOP because the no-hedging rule was not cross-linked to the access-type rule.
- **Named fields without explicit callbacks could be omitted** — The "briefly note" phrasing for fields without explicit write callbacks was too weak, causing the RESEN field (reset-enable output) to be entirely missing from WDOGCONTROL's `write_effect`.
- **Docstring-stated immediate write effects not synthesized with DML code** — No instruction told the model to treat a register/field description that explicitly states an immediate write effect (e.g., "Write sets counter") as authoritative evidence that must appear in `write_effect`. This caused WDOGLOAD's immediate counter reload (stated in the XML description) to be contradicted by the LLM's conditional-code reading.

### Changes made

| Function | Change | Addresses root cause |
|---|---|---|
| `_single_chunk_prompt` | Rewrote the access-guard rule from "Do NOT apply write-access guards to read_effect" to "MUST NEVER appear in read_effect under any circumstances … and even then, NEVER carry that condition over into read_effect." | Spurious lock-guard in read_effect |
| `_single_chunk_prompt` | Changed keyword exclusion of platform names from a plain list item to "STRICTLY FORBIDDEN and MUST NEVER appear … under any circumstances." | Artifact keywords |
| `_single_chunk_prompt` | Strengthened both-directions rule from "must be described" to "MUST be described … For every boolean enable or mode bit … explicitly describe … SET (written 1) AND … CLEARED (written 0) — omitting either direction is an error." | Missing transition direction |
| `_single_chunk_prompt` | Tightened write-only read_effect rule to "state definitively that reads are not defined … do NOT use hedging phrases such as 'typically', 'may', or 'or is not implemented'." | Write-only hedging |
| `_single_chunk_prompt` | Strengthened field-coverage text from "briefly note … do not omit documented field semantics" to "MUST still describe … NEVER omit a named field with documented hardware semantics. Every named field … MUST be accounted for." | Incomplete field coverage |
| `_single_chunk_prompt` | Extended the immediate-vs-deferred rule with: "If the register or field description explicitly states an immediate write effect … this documented immediate effect MUST be reflected … do not let a conditional code path negate a clearly stated unconditional write effect." | Docstring immediate effects |
| `_map_chunk_prompt` | Applied the same six changes to write_clues/read_clues/keyword_clues equivalents, including "MUST NEVER appear in read_clues", "STRICTLY FORBIDDEN" for tool names, both-directions for FIELD callbacks, definitiveness for write-only, and docstring-stated immediate effects. | All six root causes (MAP phase) |
| `_reduce_prompt` | Applied the same six changes to the synthesis rules, including the MUST-NEVER guard rule, STRICTLY FORBIDDEN keywords, both-directions MUST, write-only definitiveness, field-coverage NEVER-omit, and docstring-immediate-effect synthesis instruction. | All six root causes (REDUCE phase) |
| `_reduce_prompt` | Expanded the `write_effect` synthesis bullet to state: "For any field mentioned in the clues but lacking an explicit callback, if its hardware purpose is evident … you MUST still describe what writing that field controls — NEVER omit a named field with documented hardware semantics." | Incomplete field coverage in synthesis |

### Issues addressed

| register | field/dimension | severity |
|---|---|---|
| WDOGPCELLID0 | read_effect / accuracy | major |
| WDOGPCELLID1 | read_effect / accuracy | major |
| WDOGPCELLID2 | read_effect / accuracy | major |
| WDOGPCELLID3 | read_effect / accuracy | major |
| WDOGPERIPHID0 | read_effect / accuracy | major |
| WDOGPERIPHID1 | read_effect / accuracy | major |
| WDOGPERIPHID2 | read_effect / accuracy | major |
| WDOGPERIPHID3 | read_effect / accuracy | major |
| WDOGPERIPHID4 | read_effect / accuracy | major |
| WDOGLOAD | keywords / accuracy | minor |
| WDOGITCR | keywords / accuracy | minor |
| WDOGITCR | write_effect / coverage | major |
| WDOGITOP | read_effect / accuracy | minor |
| WDOGCONTROL | write_effect / coverage | critical |
| WDOGCONTROL | keywords / coverage | major |
| WDOGLOAD | write_effect / accuracy | major |
| _device_level | capability_keywords / accuracy | minor |

### Expected improvement

Re-running the tool should eliminate all spurious write-lock conditions from `read_effect` descriptions of ID/status registers, remove 'DML'/'Simics' from keyword lists, produce complete write descriptions for all named fields including those without explicit callbacks (e.g., RESEN in WDOGCONTROL), accurately capture both directions of boolean-field transitions (e.g., WDOGITCR write-1/write-0), and give definitive (non-hedging) read_effect text for write-only registers such as WDOGITOP.

## Iteration 4 — Fix keyword pollution, field-coverage gaps, and read-guard hallucination

### Root causes identified

- **Simulator API calls leaking into keywords.**  When DML code calls platform functions such as `SIM_cycle_count()`, the LLM was converting the function name into a hardware keyword (e.g. `simulation-cycle-count`).  The existing exclusion list only mentioned "DML internal function names" but said nothing about simulator/platform API calls.

- **Cross-register capability attribution in keywords.**  The LLM included hardware concepts *owned by a different register* (e.g. `clock-divider` from WDOGCONTROL appearing in WDOGVALUE's keywords) because the code for one register references values configured elsewhere.  No prompt rule prevented this.

- **Named fields without explicit callbacks omitted or under-described in `write_effect`.**  Despite existing instructions to "NEVER omit a named field with documented hardware semantics", the LLM applied a generic "written value stored, no effect" fallback for fields like RESEN that have no explicit callback but have a clearly implied hardware output role.  There was no guidance on *how* to derive hardware meaning from a field's name/docstring, nor a requirement to describe both enabled and disabled states.

- **Write-guard / lock conditions polluting `read_effect` of read-only registers.**  The existing write-guard rule correctly prohibited locks from appearing in `read_effect`, but the LLM still mentioned WDOGLOCK state in `read_effect` for read-only peripheral-ID registers.  The rule lacked a specific call-out for read-only registers.

- **Keywords not covering all primary side-effects documented in the register description.**  Registers like WDOGINTCLR (whose description says "clears interrupt AND reloads counter") were missing keywords for one of those effects.  There was no instruction to derive keywords from the register description/docstring in addition to its callbacks.

- **Cross-register field references labelled "undocumented".**  When a field defined in register B appears as a condition inside register A's callback, the LLM called it "undocumented" because it was not visible in register A's context window.

---

### Changes made

All changes are to `analyze_register_side_effect_tool.py`.  No device-specific logic was added.

| # | Function / constant | What changed | Why it addresses the root cause |
|---|--------------------|--------------|---------------------------------|
| 1 | `_single_chunk_prompt` — keywords exclusion list | Added two bullets: *(a)* simulator/platform API function names (e.g. `SIM_*`) must not become keywords — translate to their observable hardware effect; *(b)* hardware capabilities owned by a different register must not be claimed here. | Prevents `simulation-cycle-count` and cross-register `clock-divider` from appearing in the wrong register's keyword list. |
| 2 | `_single_chunk_prompt` — keywords coverage guidance | Expanded "Think hardware architecture…" paragraph: added "Ensure keywords span ALL primary capabilities… If the register description mentions a side-effect (e.g. 'clears interrupt', 'reloads counter', 'enables reset output'), include a keyword for that effect." | Closes coverage gaps for WDOGINTCLR (`counter-reload`), WDOGCONTROL (`reset-enable`, `clock-step`), and similar registers. |
| 3 | `_single_chunk_prompt` — `write_effect` field-coverage instruction | After "every named field MUST be accounted for … even without a callback", added: "When deriving hardware purpose from a field's name and docstring alone, describe both the enabled and disabled states (e.g. a field that enables a hardware output must state what that output does when the field is set AND when it is cleared)." | Directly fixes RESEN in WDOGCONTROL: requires describing both the reset-enabled and reset-disabled states even with no explicit callback. |
| 4 | `_single_chunk_prompt` — write-guard rule | Added: "This applies especially to read-only registers: NEVER mention locks, write-enable keys, or write-protection state in the read_effect of a register that software cannot write." | Stops WDOGLOCK mention in `read_effect` of WDOGPERIPHID0 and WDOGPERIPHID2. |
| 5 | `_single_chunk_prompt` — ADDITIONAL RULES | New rule: "When the DML code references a field, signal, or register name that belongs to a different register, do NOT assert it is 'undocumented' — it may be fully documented in its own register's context." | Fixes the "undocumented INTEN field" issue in WDOGLOAD's `write_effect`. |
| 6–7 | `_map_chunk_prompt` — keywords exclusion + coverage | Same additions as changes 1–2, adapted to MAP-phase indentation. | Ensures the same keyword discipline flows through the MAP path for large chunked registers. |
| 8 | `_map_chunk_prompt` — write-guard rule | Same read-only clarification as change 4, adapted to `read_clues`. | Consistent guard against lock leakage in the MAP phase. |
| 9–10 | `_reduce_prompt` — keywords exclusion + coverage | Same additions as changes 1–2. | Prevents MAP phase from synthesising simulator-API keywords or cross-register capabilities into the final REDUCE output. |
| 11 | `_reduce_prompt` — write-guard rule | Same read-only clarification as change 4, adapted to REDUCE `read_effect`. | Consistent guard in the REDUCE path. |
| 12 | `_reduce_prompt` — field-without-callback guidance | Same both-directions guidance as change 3, added to the REDUCE field-coverage paragraph. | Ensures the REDUCE step describes both directions for fields inferred from name/docstring. |
| 13 | `_reduce_prompt` — cross-register undocumented rule | Same "do not assert undocumented" rule as change 5, referencing "clues" instead of "DML code". | Consistent cross-register reference handling in REDUCE. |

---

### Issues addressed

| Register | Field | Dimension |
|----------|-------|-----------|
| WDOGLOAD | write_effect | accuracy — INTEN labelled "undocumented" |
| WDOGVALUE | keywords | accuracy — `simulation-cycle-count` (SIM API leak) |
| WDOGVALUE | keywords | accuracy — `clock-divider` (cross-register attribution) |
| WDOGCONTROL | write_effect | coverage — RESEN field entirely absent |
| WDOGCONTROL | keywords | coverage — no `reset-enable` / wdogres keyword |
| WDOGCONTROL | keywords | coverage — no `clock-step` / step_value keyword |
| WDOGINTCLR | keywords | coverage — `counter-reload` absent |
| WDOGITCR | write_effect | coverage — entering test-mode direction not described |
| WDOGPERIPHID2 | read_effect | accuracy — WDOGLOCK hallucinated into read path |
| WDOGPERIPHID0 | read_effect | accuracy — WDOGLOCK mentioned in read-only register |
| _device_level | capability_keywords | accuracy — `simulation-cycle-count` propagated |
| _device_level | capability_keywords | coverage — `clock-gating` / wclk_en absent |
| _device_level | capability_keywords | coverage — `down-counter` absent |

---

### Expected improvement

On the next run the LLM should produce keyword lists that exclude simulator API artefacts and cross-register concepts, include every distinct hardware output and side-effect named in the register description, correctly describe both transition directions for all boolean enable/mode fields (including those without explicit callbacks), and no longer mention write-protection locks in `read_effect` of read-only registers.

---

## Iteration 5 — Fix invisible bare fields, keyword transitive-effect contamination, and unconditional fixed-value reads

### Root causes identified

- **Invisible bare FIELD nodes (bug):** `_query_register_context` only fetched FIELD nodes that either implement a TEMPLATE (`-[:IMPLEMENTS]->`) or contain a FUNCTION (`-[:CONTAINS]->`). FIELD nodes that have neither — e.g., a pure storage/control bit like `RESEN` or `step_value` — produced no items in the rendered context, making them completely invisible to the LLM. The existing prompt instruction to "never omit a named field with documented hardware semantics" was therefore ineffective: the model cannot describe what it never sees.
- **Keyword transitive-effect contamination:** No instruction distinguished direct effects from downstream consequences. The LLM assigned a keyword like `watchdog-reset` to a register that only clears an interrupt flag — because clearing the interrupt *might eventually* prevent a reset. The keyword described a downstream possibility, not what the register directly does.
- **Conditional language in fixed-value read descriptions:** Despite the existing lock/read guard rule, the LLM produced conditional phrasing (e.g., "if the lock condition is not met…") in `read_effect` for registers that always unconditionally return a fixed constant. No rule explicitly required these to be stated unconditionally.

### Changes made

| Location | What changed | Why it addresses the root cause |
|---|---|---|
| `_query_register_context` | Added a new Cypher query (`all_field_rows`) that fetches **all** FIELD children of the register. Tracks which field names are already covered by the existing template/function queries (`covered_field_names`). Builds a `field_declarations` list for uncovered fields that have a non-empty docstring or source text. Returns this list as a new `"field_declarations"` key in the context dict. | Directly fixes the invisible-field bug: bare FIELD nodes now appear in the rendered prompt context. |
| `_build_items_list` | Added optional `field_declarations` parameter. Appends each declaration as an item with `kind="field_declaration"`. | Integrates bare fields into the items list that gets chunked and rendered. |
| `_render_items` | Added `elif kind == "field_declaration":` branch that emits a `=== FIELD DECLARATION [field: …] ===` header plus a NOTE directing the LLM to derive hardware purpose from the name/description. | Makes bare fields explicitly visible in every prompt variant (single-chunk, MAP, REDUCE). |
| `_analyse_register` | Changed `self._build_items_list(templates, functions)` call to pass `context.get("field_declarations", [])` as the third argument. | Wires the new context data through to the items list. |
| `_single_chunk_prompt` — keywords section | Added: *"Keywords name DIRECT effects only — not downstream consequences. If this register clears an interrupt flag but does not directly assert a reset or other output signal, use an interrupt-related keyword, not a reset or power keyword."* | Prevents the LLM from substituting downstream-consequence keywords for direct-effect keywords. |
| `_single_chunk_prompt` — ADDITIONAL RULES | Added rule: *"For registers that always return a fixed, constant value (e.g., peripheral ID, PrimeCell ID, version code, or component identification registers), read_effect MUST state this unconditionally — no conditional clause of any kind (lock state, access mode, write-protection, or any other condition) may qualify the statement."* | Forces unconditional language for fixed-value registers, eliminating spurious lock-state conditionals in `read_effect`. |
| `_map_chunk_prompt` — keyword_clues section | Same direct-effects-only rule appended after the cascaded-sequence instruction. | Consistent enforcement in the MAP phase. |
| `_map_chunk_prompt` — ADDITIONAL RULES | Same fixed-value unconditional read rule. | Consistent enforcement in the MAP phase. |
| `_reduce_prompt` — keywords section | Same direct-effects-only rule. | Consistent enforcement in the REDUCE phase. |
| `_reduce_prompt` — rules | Same fixed-value unconditional read rule. | Consistent enforcement in the REDUCE phase. |

### Issues addressed

| Register | Field/dimension | Severity | Root cause targeted |
|---|---|---|---|
| `WDOGCONTROL` | `write_effect / coverage` | major | Bare field `RESEN` (bit[1]) invisible — fixed by bare-field query |
| `WDOGCONTROL` | `write_effect / coverage` | major | Bare field `step_value` (bits[4:2]) invisible — fixed by bare-field query |
| `WDOGCONTROL` | `keywords / coverage` | major | `RESEN` invisible → no reset-output keyword — fixed by bare-field query + DIRECT-only rule |
| `WDOGCONTROL` | `keywords / coverage` | minor | `step_value` invisible → no clock-divider keyword — fixed by bare-field query |
| `WDOGINTCLR` | `keywords / accuracy` | minor | `watchdog-reset` is a transitive consequence, not a direct effect — fixed by DIRECT-only keyword rule |
| `WDOGPERIPHID7` | `read_effect / accuracy` | minor | Lock-state conditional in fixed-value register read — fixed by unconditional fixed-value read rule |

*(The `_device_level / capability_keywords / wclk_en` issue was not targeted: `wclk_en` is an external hardware input signal that does not appear in any register's DML code, so it cannot be derived from code-only analysis without device-specific knowledge.)*

### Expected improvement

On the next run, bare FIELD nodes with documented hardware semantics will appear in the LLM prompt context and be covered in `write_effect`/`keywords`; keyword lists will reflect only what each register directly controls; and fixed-value identification registers will produce unconditional `read_effect` descriptions with no lock-state qualifications.
