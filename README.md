# Project Ampwave

**Goal:** model how a material absorbs sound in an impedance tube, from a mesh and a material definition, with a local tool that anyone on the team can run.

Project Ampwave is an AI-assisted acoustic simulation workflow built on [openCFS](https://opencfs.org). A small local web page (the GUI) sets up an impedance-tube run, calls the solver, and writes the absorption results, graphs and a ParaView script. It can also run a rigid box with objects and foam, which is where the project started.

## What you need

Python code in this repository uses **only the standard library**: nothing to `pip install`. Three outside programs are needed, and they are **not** in this repository:

| Program | Needed for | Version this was checked on |
|---|---|---|
| Python 3 | everything | 3.14 (older versions are untested) |
| [openCFS](https://opencfs.org) (`cfs` and `cfstool`) | every run (required) | 26.10 |
| [Gmsh](https://gmsh.info) | the built-in tube and the box (an uploaded-mesh tube does not need it) | 4.15.2 |
| [ParaView](https://www.paraview.org) with the CFSReader plugin | viewing results in 3D (optional) | 6.2.0 |

Other versions may work; they have not been tested. Check the licence terms of each program for your use before installing it.

## Quick start

```bash
git clone <URL of this repository>
cd <the cloned folder>
python3 -I scripts/check_setup.py      # says what is found and what is missing
python3 -I gui.py              # then open http://127.0.0.1:8765/
```

`scripts/check_setup.py` changes nothing; it reports Python, openCFS, Gmsh and ParaView, and how to fix anything missing.
The GUI listens on the loopback address only (127.0.0.1), needs no packages and sends nothing off the machine. Use `--port 8766` if 8765 is taken.

### Telling Ampwave where the programs are

Each program is looked for in this order: an environment variable, then your `PATH`, then the usual install places (macOS `/Applications`, `/opt`, `/usr/local/bin`).
If yours is somewhere else, set the variable before starting:

| Variable | Points at |
|---|---|
| `AMPWAVE_CFS` | the openCFS `cfs` program |
| `AMPWAVE_CFSTOOL` | `cfstool` (normally found next to `cfs`) |
| `AMPWAVE_GMSH` | `gmsh` |
| `AMPWAVE_PVPYTHON` | ParaView's `pvpython` |
| `AMPWAVE_CFSREADER` | ParaView's `CFSReader.so` plugin |

```bash
export AMPWAVE_CFS=/path/to/openCFS/bin/cfs
python3 -I scripts/check_setup.py
```

## Using the GUI: the impedance tube

The page opens on the **Impedance Tube** with the **uploaded-mesh** option selected.

**1. Add a mesh.** A `.cdb` file (ANSYS format, for example from Cubit) of the whole tube with the sample inside it. It must have:
- an element group named exactly **`Air`** and one named exactly **`Sample`**, together covering every element, sharing nodes where they meet;
- a node group named **`source`** (the inlet pressure is applied there);
- hexahedral elements, units in metres, the tube axis along y at x = z = 0, radius 19.9 mm (within 2%), the inlet at y = 0, microphones in air with 20 mm clear of the sample front.

The page checks all of this on upload and says what is wrong. Limits: 300,000 elements, 400,000 nodes, 30 MB. Meshes are stored in `meshes_user/` and **stay on your machine**.

**2. Choose the Sample material.** From the materials library: foams and uploaded table materials (not plates).

**3. Set the frequencies and run.** One openCFS harmonic solve covers the whole sweep (about a second for a typical mesh). Two microphones on the axis, 31.75 mm apart, give the absorption by the two-microphone method (ISO 10534-2). The usable band for that spacing is about **541 to 4865 Hz**; points outside it are flagged.

**The other tube option** builds the tube itself in Gmsh (463.8 mm long, 39.8 mm across) with layers you choose; it runs one solve per frequency and takes longer.

### Your own materials

A material is four tables of `frequency (Hz)  value` per line, all on the same frequencies:

| File | Meaning |
|---|---|
| `rho_real.txt` | effective density, real part (kg/m³): inertia of the air in the pores |
| `rho_imag.txt` | effective density, imaginary part: viscous loss (zero or negative) |
| `K_real.txt` | bulk modulus, real part (Pa): stiffness |
| `K_imag.txt` | bulk modulus, imaginary part: thermal loss (zero or positive) |

Add them on the page; they are checked (same frequencies, signs, positive real parts) and kept in `materials_user/`, local only.

### What a tube run writes

Everything goes into `runs/<series>/<run name>/`:
- `Result Data/`: `<run>_absorption.csv` (frequency, absorption, microphone pressures, coherence, and when it exists the exact layer value and the error); `<run>_absorption.svg` (the combined plot) and separate graphs `<run>_plot_absorption.svg`, `<run>_plot_coherence.svg`, `<run>_plot_mic_pressure.svg`;
- `Solver Files/`: the openCFS input `.xml` and its `.info.xml`;
- the material tables, `history/` (microphone pressures), `results_hdf5/` (the solver result) and `run.log`;
- `<run>_paraview.py`, a script to show the run in ParaView (`pvpython <run>_paraview.py --png picture.png`);
- a row appended to `summary.csv` (the run's settings, versions, flags and timings).

The coherence graph is 1 at every frequency by construction (one deterministic solution), so it shows that the two microphones see the same wave; it is **not** a test of the model.

## Command line

The box and its objects run from a manifest file, no GUI needed:

```bash
python3 -I scripts/run_box.py manifests/manifest_box.json
```

`manifests/manifest_*.json` are worked examples (empty box, cylinder, sphere, perforated plate, foam). `scripts/validate_manifest.py` checks a manifest before any run, and the GUI uses the same checks.

## Tests

```bash
python3 -I -m unittest discover -s tests -p 'test_*.py'
node tests/js_form_test.js        # the page's JavaScript (needs Node)
```

Tests that run the solver or Gmsh are skipped when those programs are not found, so the suite passes on a machine without them. Without them, you have only checked the code, not the physics: run `scripts/check_setup.py` too.
Set `AMPWAVE_TEST_CDB` to a real `.cdb` mesh to include the extra real-mesh test.

## Folder layout

The root holds only `gui.py`, `.gitignore` and this README; everything else is in a folder.

| Path | What it is |
|---|---|
| `gui.py` | starts the local web page (`python3 -I gui.py`) |
| `gui/` | the page itself (HTML, JavaScript, CSS) |
| `scripts/` | all the Python code: `gui_api.py` (the page's back end), `run_box.py` (the box driver and command line), `tube_env.py`, `mesh_tube.py`, `perforate.py`, `absorption.py` (the impedance tube, the plate model, the absorption maths), `validate_manifest.py` (pre-run checks), `user_materials.py` (the materials library), `tools.py` and `check_setup.py` (finding the outside programs, and the setup check), `paraview_script.py` and `paraview_view_run.py` (ParaView), `sweep_report.py` and `plot_slabs.py` (reports and plots) |
| `manifests/` | the example run files for the command line (empty box, cylinder, sphere, perforated plate, foam) |
| `data/` | `materials_library.json`, the built-in materials |
| `templates/` | the solver and mesh input templates and the ParaView script templates |
| `environments/impedance_tube/` | the tube's fixed dimensions and where they came from |
| `tests/` | the test suites |
| `runs/`, `meshes_user/`, `materials_user/` | **local only** (not in git): results, your meshes, your materials |

## Limits

- Only one exporter's `.cdb` with hexahedra has been tested. `.msh` files and tetrahedra are not supported on the uploaded-mesh tube.
- Flat-faced samples that fill the bore and reach the tube end get an exact layer value to compare against. Other shapes run without one (flagged `NO_EXACT_VALUE`) and are checked only on generated meshes.
- Mesh resolution matters: on a coarse 8 mm mesh, absorption was up to about 0.02 to 0.05 from the exact value at the top of the band. The page warns when the mesh is coarse for the frequency.
- Materials are equivalent fluids from tables you supply; they are not checked against measurements.
- The ParaView script was checked headless with ParaView 6.2.0, not inside the ParaView window. Checked on macOS; Linux and Windows are untested.
- Time convention is e^{+jωt}.

## Data and sharing

Your uploaded meshes, materials and run results are **local files, deliberately not in this repository** (see `.gitignore`).
Meshes and material data can be restricted or confidential: confirm the classification before putting any of it in a shared place.
Do not add secrets, `.env` files, or solver builds to the repository.

## Reproducing a run

Every run records the openCFS and Gmsh versions, the input files, and a SHA-256 of the mesh used, so a result can be traced to the exact inputs.
