# IMHPunit Wiki

AI-generated wiki for the **IMH2 P-Unit DML device model** (`imh2_punit_fmod_m4`).

## Source Repository

| Field       | Value                                                   |
|-------------|---------------------------------------------------------|
| Model       | `imh2_punit_fmod_m4`                                    |
| Description | Simics DML device model for power management and thermal control in the Gen4 P-Unit hardware module |

## Content Location

```
wikis/imhpunit/wiki/
```

Pages generated:

| Page                                   | Description                              |
|----------------------------------------|------------------------------------------|
| Overview_and_System_Architecture.md   | System overview, architecture diagram    |
| Register_Banks.md                      | All register bank definitions            |
| Active_Registers_and_Side-Effects.md  | Register side effects and active fields  |
| Input_Interfaces_PORT.md              | PORT input interface descriptions        |
| Output_Interfaces_CONNECT.md          | CONNECT output interface descriptions    |
| Sideband_Bus_Implementation.md        | Sideband bus design                      |
| Event_Handlers.md                     | Event handling logic                     |
| Method_Call_Graphs.md                 | Call graphs for key methods              |
| Feature_*.md                          | Per-feature deep-dives (DMA, GPIO, MSI-X, PCIe, Power, Thermal, Timers, …) |
| Hardware-Software_Interaction.md      | HW/SW interaction patterns               |

## Generation Pipeline

- **Tool**: potpie *repowiki* skill  
- **Output format**: Markdown pages under `wiki/`

---

## How to Generate This Wiki

Follow the steps in [docs/scip_dml_quickstart.md](../../docs/scip_dml_quickstart.md).
The imhpunit-specific configuration files are already prepared in `wikis/imhpunit/configs/`:

| File | Destination | Purpose |
|------|-------------|---------|
| `configs/dlsconfig.json` | `<vp-repo-root>/dlsconfig.json` | Tells the DML SCIP indexer to process `imh2-punit-fmod-m4` |
| `configs/.potpieallowed.json` | `<vp-repo-root>/.potpieallowed.json` | Restricts graph construction to the relevant `imh2-punit-fmod-m4` source trees |

### Steps

1. **Clone and build the VP repository** (see Quickstart Step 1).  
   Use the `imh2-punit-fmod-m4` device for the build:
   ```sh
   cd vp/srv-pm
   /nfs/site/disks/central_tools_tree/sles15/methodology/stable/bin/vp platform setup 'srv-pm-7'
   /nfs/site/disks/central_tools_tree/sles15/methodology/stable/bin/vp platform build 'srv-pm-7' 'imh2-punit-fmod-m4'
   ```

2. **Copy the two config files** to the VP repo root:
   ```sh
   cp wikis/imhpunit/configs/dlsconfig.json        $VP_REPO_ROOT/dlsconfig.json
   cp wikis/imhpunit/configs/.potpieallowed.json   $VP_REPO_ROOT/.potpieallowed.json
   ```

3. **Complete Steps 2–7** of the quickstart (start services, parse repo, verify graph).

4. **Run the repowiki skill** against the parsed project to regenerate the wiki pages.
Below is the reference command:
```bash
.venv/bin/python3 potpie_cli.py parse repo /nfs/site/home/jinlongj/workarea/vp --force 2>&1 | tee parse-imhpunit.log
.venv/bin/python3 potpie_cli.py device-wiki -p <project-id-from-parse-result> -d imh-punit-fmod-m4 -o ./imhpunit-wiki-jjl/
```

---

## Generation History

| Date       | Author      | Version / Notes                          |
|------------|-------------|------------------------------------------|
| 2026-04-08 | Jinlong Jiang | Initial wiki generation for `imh2_punit_fmod_m4`; migrated alongside directory restructure from `delivery-snapshot/` to `wikis/` |
