"""Where the outside programs are. Standard library only.

Project Ampwave needs three programs that are not part of this repository:
  openCFS (`cfs`, `cfstool`)   required   the solver
  Gmsh                         required for the built-in tube and the box (an uploaded-mesh tube does not need it)
  ParaView (`pvpython`)        optional   viewing results

Each is looked for in this order, and the first hit wins:
  1. an environment variable      AMPWAVE_CFS, AMPWAVE_CFSTOOL, AMPWAVE_GMSH, AMPWAVE_PVPYTHON, AMPWAVE_CFSREADER
  2. the PATH                     `cfs`, `cfstool`, `gmsh`, `pvpython`
  3. a usual install place        (macOS /Applications, or an openCFS build folder next to this one: ../build/bin)
If nothing is found the name is returned unchanged, so the program that needs it fails with its own "not found" message;
`python3 -I scripts/check_setup.py` explains which one is missing.
"""
import glob
import os
import shutil
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here

ENV = {"cfs": "AMPWAVE_CFS", "cfstool": "AMPWAVE_CFSTOOL", "gmsh": "AMPWAVE_GMSH", "pvpython": "AMPWAVE_PVPYTHON",
       "cfsreader": "AMPWAVE_CFSREADER"}

# Where each program usually is (newest first where there can be several versions).
_CANDIDATES = {
    "cfs": [str(HERE.parent / "build" / "bin" / "cfs"), "/opt/openCFS/bin/cfs", "/usr/local/bin/cfs"],
    "cfstool": [str(HERE.parent / "build" / "bin" / "cfstool"), "/opt/openCFS/bin/cfstool", "/usr/local/bin/cfstool"],
    "gmsh": ["/Applications/Gmsh.app/Contents/MacOS/gmsh", "/usr/local/bin/gmsh", "/usr/bin/gmsh"],
    "pvpython": ["/Applications/ParaView-*.app/Contents/bin/pvpython", "/opt/ParaView*/bin/pvpython", "/usr/bin/pvpython"],
    "cfsreader": ["/Applications/ParaView-*.app/Contents/Plugins/CFSReader/CFSReader.so",
                  "/opt/ParaView*/lib/paraview-*/plugins/CFSReader/CFSReader.so",
                  "/usr/lib/*/paraview-*/plugins/CFSReader/CFSReader.so"],
}


def _usable(path):
    return os.path.isfile(path) and (os.access(path, os.X_OK) or path.endswith(".so"))


def find(name):
    """Full path of the program, or the bare name if it was not found (see the module text)."""
    var = os.environ.get(ENV[name])
    if var:
        return var
    if name != "cfsreader":
        on_path = shutil.which(name)
        if on_path:
            return on_path
    for pattern in _CANDIDATES[name]:
        hits = sorted(glob.glob(pattern), reverse=True)
        for hit in hits:
            if _usable(hit):
                return hit
    # cfstool normally sits beside cfs
    if name == "cfstool":
        beside = Path(find("cfs")).with_name("cfstool")
        if beside.is_file():
            return str(beside)
    return name


def found(name):
    """True if find(name) points at a real file."""
    return os.path.isfile(find(name))


def cfsreader_candidates():
    """Every CFSReader plugin file that exists, the one named by the environment variable first."""
    out = []
    var = os.environ.get(ENV["cfsreader"])
    if var:
        out.append(var)
    for pattern in _CANDIDATES["cfsreader"]:
        out += sorted(glob.glob(pattern), reverse=True)
    return out
