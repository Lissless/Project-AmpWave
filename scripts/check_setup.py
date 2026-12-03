"""Check that this machine can run Project Ampwave. Standard library only. Changes nothing.

    python3 -I scripts/check_setup.py

Reports Python, openCFS (cfs, cfstool), Gmsh and ParaView: where each was found, its version, and what to do when it is missing.
Exit code 0 when everything required is there, 1 when something required is missing.
Required: Python 3 and openCFS. Gmsh is needed for the built-in tube and the box (not for an uploaded-mesh tube).
ParaView is optional (viewing results only).
"""
import re
import subprocess
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
sys.path.insert(0, str(CODE))
import tools

CHECKED = {"python": "3.14", "cfs": "26.10", "gmsh": "4.15.2", "paraview": "6.2.0"}


def _run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return (r.stdout + r.stderr).strip()
    except (OSError, subprocess.SubprocessError) as e:
        return None


def _version(text):
    m = re.search(r"(\d+\.\d+(?:\.\d+)?)", text or "")
    return m.group(1) if m else "unknown"


def main():
    ok = True
    lines = []

    def report(name, state, detail, fix=None):
        lines.append(f"  [{state:^7}] {name:<10} {detail}")
        if fix and state != "ok":
            lines.append(f"{'':>13}{fix}")

    v = sys.version_info
    report("Python", "ok" if v >= (3, 9) else "MISSING", f"{v.major}.{v.minor}.{v.micro} (checked on {CHECKED['python']}; older is untested)",
           "Install Python 3.9 or newer.")
    ok &= v >= (3, 9)

    cfs = tools.find("cfs")
    if tools.found("cfs"):
        text = _run([cfs, "--version"])
        report("openCFS", "ok", f"{cfs}  version {_version(text)} (checked on {CHECKED['cfs']})")
        if text is None:
            report("openCFS", "WARN", "found, but it did not start")
    else:
        ok = False
        report("openCFS", "MISSING", "`cfs` not found",
               "Install openCFS (https://opencfs.org) and either put `cfs` on PATH or set AMPWAVE_CFS=/full/path/to/cfs")

    cfstool = tools.find("cfstool")
    if tools.found("cfstool"):
        report("cfstool", "ok", cfstool)
    else:
        report("cfstool", "MISSING", "`cfstool` not found (the built-in box and tube need it to convert results)",
               "It comes with openCFS, next to `cfs`. Or set AMPWAVE_CFSTOOL=/full/path/to/cfstool")

    gmsh = tools.find("gmsh")
    if tools.found("gmsh"):
        report("Gmsh", "ok", f"{gmsh}  version {_version(_run([gmsh, '-version']))} (checked on {CHECKED['gmsh']})")
    else:
        report("Gmsh", "MISSING", "not found (needed for the built-in tube and the box; an uploaded-mesh tube does not need it)",
               "Install Gmsh (https://gmsh.info) and put `gmsh` on PATH or set AMPWAVE_GMSH=/full/path/to/gmsh")

    pv = tools.find("pvpython")
    if tools.found("pvpython"):
        reader = tools.cfsreader_candidates()
        report("ParaView", "ok", f"{pv}  (checked on {CHECKED['paraview']})")
        if reader:
            report("CFSReader", "ok", reader[0])
        else:
            report("CFSReader", "MISSING", "plugin not found (ParaView needs it to open .cfs result files)",
                   "Set AMPWAVE_CFSREADER=/full/path/to/CFSReader.so, or load it in ParaView: Tools > Manage Plugins.")
    else:
        report("ParaView", "skipped", "not found (optional: only for viewing results; every run still writes its CSV and plots)",
               "Install ParaView and set AMPWAVE_PVPYTHON=/full/path/to/pvpython if you want the 3D views.")

    for folder in ("runs", "meshes_user", "materials_user"):
        d = HERE / folder
        try:
            d.mkdir(exist_ok=True)
            probe = d / ".write_test"
            probe.write_text("x")
            probe.unlink()
            report(folder, "ok", "writable")
        except OSError as e:
            ok = False
            report(folder, "MISSING", f"cannot write here: {e}")

    print("Project Ampwave setup check\n")
    print("\n".join(lines))
    print()
    if ok:
        print("Everything required is in place. Start the GUI with:  python3 -I gui.py")
    else:
        print("Something required is missing (see above). Nothing was changed.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
