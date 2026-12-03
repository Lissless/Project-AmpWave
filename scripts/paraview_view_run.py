"""Show one Project Ampwave run in ParaView: a pressure slice through the air, the object (rigid cylinder or sphere)
as a grey surface, and the point sources as red points. Can also animate one cycle of the harmonic result.
Standard ParaView Python (paraview.simple).

Ways to use it
  1. In the ParaView window: Tools > Python Script Editor, File > Open this file, Run. CFS_FILE below is a full path;
     change it to view another run. With ANIMATE = True the scene is left ready to play: press the Play button
     (the time runs 0 to 1 = one full cycle of the pressure).
  2. Headless picture (no window):
       .../pvpython scripts/paraview_view_run.py <run>.cfs [picture.png]
  3. Headless frames of one cycle, as numbered pictures in a folder:
       .../pvpython scripts/paraview_view_run.py <run>.cfs <folder> --frames 24

What it shows
  * air slice (plane normal to z at SLICE_Z), coloured by pressure, fixed range +-RANGE Pa. The field is singular
    at a point source, so a fixed range stops the source nodes from washing out the picture.
      ANIMATE = True : the pressure at the current phase, p(t) = Re{ p * exp(j 2 pi t) }, t from 0 to 1 (array
                       "acouPressure", from the reader's "Animate Harmonic / Modal Results" option)
      ANIMATE = False: the real part (array "acouPressureReal"), which does not change.
  * region "object": the cylinder or sphere surface (grey).
  * nodal groups src1, src2, ...: one vertex per point source, drawn as a large red point.
Checked on ParaView 6.2.0, headless. NOT checked: running it in the ParaView window (menu names are from a
screenshot) and pressing Play there.
"""
import os
import sys
from paraview.simple import *

import glob, os
PLUGIN = os.environ.get("AMPWAVE_CFSREADER") or next(iter(sorted(glob.glob(
    "/Applications/ParaView-*.app/Contents/Plugins/CFSReader/CFSReader.so"), reverse=True)), "CFSReader.so")
# Full path, because ParaView's own working folder is not this folder. Change it to view another run.
CFS_FILE = "/Users/alisalee.aaron/Documents/Innovation_Jailbreak/OpenCFS_Exploration/cfs/Project_Ampwave/runs/point_source_demo/rigid_cylinder/results_hdf5/rigid_cylinder.cfs"
ANIMATE = True          # True: pressure over one cycle (can be played); False: the real part only
N_FRAMES = 60           # frames of the animation in the window (one cycle)
SLICE_Z = 0.35          # metres. 0.35 passes through source 1 and cuts the cylinder (z 0.1 to 0.4)
RANGE = 30.0            # colour range, Pa (the data runs from about -101 to +30 near the sources)
SLICE_OPACITY = 0.55    # below 1 so sources and the object behind or under the slice stay visible
POINT_SIZE = 22
SHOW_OBJECT = True      # the grey "object" region (rigid cylinder, sphere or plate)

out_path, frames = None, 0
argv = sys.argv[1:]
if "--frames" in argv:
    i = argv.index("--frames")
    frames = int(argv[i + 1])
    del argv[i:i + 2]
if argv and argv[0].endswith(".cfs"):
    CFS_FILE = argv[0]
    out_path = argv[1] if len(argv) > 1 else None

LoadPlugin(PLUGIN, ns=globals())


def reader(regions, groups):
    r = OpenDataFile(CFS_FILE)
    r.UpdatePipelineInformation()
    r.Regions = regions
    r.NodalGroups = groups
    return r


air = reader(["air"], [])
if ANIMATE:
    air.AnimateHarmonicModalResults = 1      # makes the "acouPressure" array that follows the phase
obj = reader(["object"], []) if SHOW_OBJECT else None
_probe = reader(["air"], [])          # only used to read the names of the point-source groups, then removed
src_names = [n for n in _probe.GetProperty("NamedNodeArrayInfo")[0::2] if str(n).startswith("src")]
Delete(_probe)
del _probe
srcs = reader([], src_names) if src_names else None

view = GetActiveViewOrCreate("RenderView")
view.OrientationAxesVisibility = 1
view.UseColorPaletteForBackground = 0
view.Background = [0.12, 0.12, 0.14]

# air slice coloured by pressure
ARRAY = "acouPressure" if ANIMATE else "acouPressureReal"
sl = Slice(Input=air)
sl.SliceType = "Plane"
sl.SliceType.Origin = [0.5, 0.25, SLICE_Z]
sl.SliceType.Normal = [0, 0, 1]
d = Show(sl, view)
d.Opacity = SLICE_OPACITY
ColorBy(d, ("POINTS", ARRAY))
lut = GetColorTransferFunction(ARRAY)
lut.ApplyPreset("Cool to Warm", True)
lut.RescaleTransferFunction(-RANGE, RANGE)
lut.AutomaticRescaleRangeMode = "Never"
d.SetScalarBarVisibility(view, True)
bar = GetScalarBar(lut, view)
bar.Title = "Pressure (Pa)" if ANIMATE else "Real pressure (Pa)"
bar.ComponentTitle = ""
bar.TitleFontSize = 14
bar.LabelFontSize = 12
bar.ScalarBarLength = 0.4
bar.WindowLocation = "Lower Left Corner"     # off to the side: in the middle it can hide a source behind it

# object surface
if obj is not None:
    do = Show(obj, view)
    do.ColorArrayName = ["POINTS", ""]      # solid colour, not coloured by data
    do.AmbientColor = do.DiffuseColor = [0.75, 0.75, 0.75]
    do.Representation = "Surface"

# point sources
if srcs is not None:
    ds = Show(srcs, view)
    ds.ColorArrayName = ["POINTS", ""]
    ds.Representation = "Points"
    ds.PointSize = POINT_SIZE
    ds.RenderPointsAsSpheres = 1
    ds.AmbientColor = ds.DiffuseColor = [1.0, 0.15, 0.1]

view.ResetCamera()
cam = GetActiveCamera()
cam.SetFocalPoint(0.5, 0.25, 0.25)
cam.SetPosition(1.5, -0.9, 1.1)
cam.SetViewUp(0, 0, 1)
view.ResetCamera(False)

scene = GetAnimationScene()
if ANIMATE:
    # the reader gives the field at any phase from 0 to 1, so play it as a sequence of N_FRAMES over one cycle
    scene.PlayMode = "Sequence"
    scene.StartTime = 0.0
    scene.EndTime = 1.0
    scene.NumberOfFrames = N_FRAMES
    scene.AnimationTime = 0.0
Render(view)

if frames or out_path:
    view.ViewSize = [1000, 650] if frames else [1400, 900]     # saved pictures: a real size, so text is not upscaled
if frames:
    if not ANIMATE:
        raise SystemExit("--frames needs ANIMATE = True")
    os.makedirs(out_path, exist_ok=True)
    for i in range(frames):
        scene.AnimationTime = i / frames          # phase 0 to just under 1 = one full cycle
        Render(view)
        SaveScreenshot(os.path.join(out_path, "frame_%03d.png" % i), view, ImageResolution=[1000, 650])
    print("wrote", frames, "frames to", out_path, "| sources found:", src_names)
elif out_path:
    SaveScreenshot(out_path, view, ImageResolution=[1400, 900])
    print("wrote", out_path, "| sources found:", src_names)
