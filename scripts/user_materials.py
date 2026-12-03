#!/usr/bin/env python3
"""User-defined materials for the materials library. Standard library only. Time convention e^{+j w t}.

Two kinds of material can be added: a **table material** (below) and a **perforated plate** (a name, a hole diameter and a
perforation ratio; the plate's thickness is chosen per layer, as for a foam). The library, built-in and user materials together,
is the one place where materials other than air are defined; a run only refers to them by name.

A user adds a table material by giving a name and four tables, the same four files an openCFS material definition can read with
sample1D: the real and imaginary parts of the complex density rho(f) in kg/m3 and of the complex bulk
modulus K(f) in Pa, each a text file of two columns, frequency in Hz and the value:

    rho_real.txt   rho_imag.txt   K_real.txt   K_imag.txt

The material is an equivalent fluid (complex density and bulk modulus that change with frequency), the same kind of model as
the Delany-Bazley foams. Ampwave reads the tables itself and interpolates them linearly in frequency for each solve, so a
run can use the material at any frequency inside the tables' range (never outside: nothing is extrapolated).

Each material is kept in its own folder, materials_user/<name>/ : the four tables written back in a clean form, meta.json (who
and when, the frequency range, a checksum of each table) and material.xml (the same material written for openCFS with
sample1D, so the folder is also a complete definition for plain openCFS; Ampwave's own runs do not use that file).

What is checked before a material is accepted (see `check_tables`): every file has two numeric columns and no more than MAX_ROWS rows;
frequencies are positive and strictly rising and are the same in all four files; no value is missing or infinite; the real
density and real bulk modulus are positive; and the loss has the sign of this solver's time convention, that is the imaginary part
of the density is never positive and the imaginary part of the bulk modulus is never negative (tables written for the other time
convention have both signs reversed and are refused with that explanation, not flipped silently).
"""
import cmath
import hashlib
import json
import math
import re
import threading
import time
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
LIBRARY_FILE = HERE / "data" / "materials_library.json"
USER_DIR = HERE / "materials_user"                 # tests point this somewhere else
TABLES = ("rho_real", "rho_imag", "K_real", "K_imag")
LABELS = {"rho_real": "density, real part (kg/m3)", "rho_imag": "density, imaginary part (kg/m3)",
          "K_real": "bulk modulus, real part (Pa)", "K_imag": "bulk modulus, imaginary part (Pa)"}
MAX_ROWS = 5000
MAX_FILE_BYTES = 150_000
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
RESERVED = {"air", "rigid", "perforated_plate"}
GRID_TOL = 1e-6                                    # relative; the four tables must share their frequencies to this
_lock = threading.Lock()
_cache = {}                                        # (name, mtime of meta.json) -> parsed tables
_lib_cache = {}                                    # (library file, its mtime, user folder, its mtime) -> the merged library


class MaterialError(ValueError):
    """A material that cannot be used (bad name, bad table, files changed on disk)."""


# ------------------------------------------------------------------ reading a table

def parse_table(text, label):
    """[(f, value), ...] from the text of one table. Blank lines and lines starting with # or % are skipped; the two columns may be
    separated by spaces, tabs, commas or semicolons. Raises MaterialError with the line number of the first problem."""
    if "\x00" in text:
        raise MaterialError(f"{label}: this is not a text file")
    rows, last_f = [], None
    for n, line in enumerate(text.lstrip("﻿").splitlines(), 1):
        s = line.strip()
        if not s or s[0] in "#%":
            continue
        parts = [p for p in re.split(r"[\s,;]+", s) if p]
        if len(parts) != 2:
            raise MaterialError(f"{label}: line {n} should have two numbers (frequency in Hz, then the value), it has {len(parts)}: {s[:60]!r}")
        try:
            f, v = float(parts[0]), float(parts[1])
        except ValueError:
            raise MaterialError(f"{label}: line {n} is not numeric: {s[:60]!r}")
        if not (math.isfinite(f) and math.isfinite(v)):
            raise MaterialError(f"{label}: line {n} has a value that is not a finite number")
        if f <= 0:
            raise MaterialError(f"{label}: line {n}: the frequency must be above 0 Hz, got {f:g}")
        if last_f is not None and f <= last_f:
            raise MaterialError(f"{label}: line {n}: the frequencies must rise (this is {f:g} Hz after {last_f:g} Hz)")
        last_f = f
        rows.append((f, v))
        if len(rows) > MAX_ROWS:
            raise MaterialError(f"{label}: more than {MAX_ROWS} rows")
    if len(rows) < 2:
        raise MaterialError(f"{label}: needs at least two rows (two frequencies); it has {len(rows)}")
    return rows


def check_tables(texts):
    """Parse and check the four tables. texts is {"rho_real": text, ...}. Returns (tables, warnings) where tables is
    {"f": [...], "rho_real": [...], "rho_imag": [...], "K_real": [...], "K_imag": [...]}; raises MaterialError for the first problem."""
    missing = [t for t in TABLES if not isinstance(texts.get(t), str) or not texts[t].strip()]
    if missing:
        raise MaterialError("missing table" + ("s" if len(missing) > 1 else "") + ": " + ", ".join(LABELS[t] for t in missing))
    parsed = {}
    for t in TABLES:
        if len(texts[t].encode("utf-8", "replace")) > MAX_FILE_BYTES:
            raise MaterialError(f"{LABELS[t]}: the file is over {MAX_FILE_BYTES // 1000} kB")
        parsed[t] = parse_table(texts[t], LABELS[t])
    f0 = [r[0] for r in parsed["rho_real"]]
    for t in TABLES[1:]:
        ft = [r[0] for r in parsed[t]]
        if len(ft) != len(f0):
            raise MaterialError(f"{LABELS[t]} has {len(ft)} rows but {LABELS['rho_real']} has {len(f0)}: the four tables must list the same frequencies")
        for i, (a, b) in enumerate(zip(f0, ft)):
            if abs(a - b) > GRID_TOL * max(abs(a), abs(b)):
                raise MaterialError(f"{LABELS[t]}: row {i + 1} is {b:g} Hz but {LABELS['rho_real']} has {a:g} Hz there: the four tables must list the same frequencies")
    tables = {"f": f0, **{t: [r[1] for r in parsed[t]] for t in TABLES}}
    warnings = []
    if min(tables["rho_real"]) <= 0:
        i = next(i for i, v in enumerate(tables["rho_real"]) if v <= 0)
        raise MaterialError(f"{LABELS['rho_real']} must be above 0; row {i + 1} ({f0[i]:g} Hz) is {tables['rho_real'][i]:g}")
    if min(tables["K_real"]) <= 0:
        i = next(i for i, v in enumerate(tables["K_real"]) if v <= 0)
        raise MaterialError(f"{LABELS['K_real']} must be above 0; row {i + 1} ({f0[i]:g} Hz) is {tables['K_real'][i]:g}")
    ri, ki = tables["rho_imag"], tables["K_imag"]
    rho_bad = [i for i, v in enumerate(ri) if v > 0]
    k_bad = [i for i, v in enumerate(ki) if v < 0]
    if rho_bad or k_bad:
        flipped = (all(v >= 0 for v in ri) and all(v <= 0 for v in ki) and (any(v > 0 for v in ri) or any(v < 0 for v in ki)))
        if flipped:
            raise MaterialError("the losses have the opposite sign to this solver's: tables written for the other time convention (e^{-jwt}) have a positive "
                                "imaginary density and a negative imaginary bulk modulus. This solver uses e^{+jwt}: the imaginary part of the density must "
                                "be 0 or negative and the imaginary part of the bulk modulus 0 or positive. Reverse the signs of the two imaginary tables "
                                "if that is what they are, and add the material again")
        if rho_bad:
            i = rho_bad[0]
            raise MaterialError(f"{LABELS['rho_imag']} must not be positive (a positive value would make the material add energy); "
                                f"row {i + 1} ({f0[i]:g} Hz) is {ri[i]:g}")
        i = k_bad[0]
        raise MaterialError(f"{LABELS['K_imag']} must not be negative (a negative value would make the material add energy); "
                            f"row {i + 1} ({f0[i]:g} Hz) is {ki[i]:g}")
    if all(v == 0 for v in ri) and all(v == 0 for v in ki):
        warnings.append("both imaginary tables are zero: the material has no loss")
    c = [math.sqrt(abs(complex(tables["K_real"][i], ki[i]) / complex(tables["rho_real"][i], ri[i]))) for i in range(len(f0))]
    if min(c) < 20 or max(c) > 5000:
        warnings.append(f"the sound speed these tables give runs from {min(c):.0f} to {max(c):.0f} m/s; check the units (kg/m3 and Pa)")
    return tables, warnings


# ------------------------------------------------------------------ the folder of one material

def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _table_text(f, v):
    return "".join(f"{a:.9g}\t{b:.10e}\n" for a, b in zip(f, v))


def material_xml(name):
    """The same material for plain openCFS, reading the four tables with sample1D."""
    return f"""<cfsMaterialDataBase xmlns="http://www.cfs++.org/material"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">

<material name="{name}">
  <acoustic>
    <density>
      <linear>
        <real> sample1D('rho_real.txt',f,1) </real>
        <imag> sample1D('rho_imag.txt',f,1) </imag>
      </linear>
    </density>
    <compressionModulus>
      <linear>
        <real> sample1D('K_real.txt',f,1) </real>
        <imag> sample1D('K_imag.txt',f,1) </imag>
      </linear>
    </compressionModulus>
  </acoustic>
</material>
</cfsMaterialDataBase>
"""


def check_name(name):
    """The name if it is allowed for a user material, else raises MaterialError."""
    if not isinstance(name, str) or not NAME_OK.match(name):
        raise MaterialError("the name must be 1 to 40 characters from A-Z a-z 0-9 _ . - and start with a letter or digit")
    low = name.lower()
    if low in RESERVED or re.match(r"^plate\d+$", low):
        raise MaterialError(f'"{name}" is reserved; choose another name')
    builtin = {k.lower() for k in json.loads(LIBRARY_FILE.read_text())}
    if low in builtin:
        raise MaterialError(f'"{name}" is already a built-in material; choose another name')
    for other in names():
        if other.lower() == low:
            raise MaterialError(f'"{other}" already exists in the library (names are not case sensitive); delete it first to replace it')
    return name


def names():
    return sorted(p.name for p in USER_DIR.iterdir() if (p / "meta.json").is_file()) if USER_DIR.is_dir() else []


def add(name, texts, source_names=None):
    """Check the tables and keep the material. Returns {"name", "f_min", "f_max", "rows", "warnings"}; raises MaterialError."""
    with _lock:
        check_name(name)
        tables, warnings = check_tables(texts)
        target = USER_DIR / name
        tmp = USER_DIR / f".adding_{name}"
        USER_DIR.mkdir(exist_ok=True)
        if tmp.exists():
            for p in tmp.iterdir():
                p.unlink()
            tmp.rmdir()
        tmp.mkdir()
        sha = {}
        for t in TABLES:
            text = _table_text(tables["f"], tables[t])
            (tmp / f"{t}.txt").write_text(text)
            sha[t] = _sha(text)
        (tmp / "material.xml").write_text(material_xml(name))
        meta = {"name": name, "added": time.strftime("%Y-%m-%d %H:%M:%S"), "f_min": tables["f"][0], "f_max": tables["f"][-1],
                "rows": len(tables["f"]), "sha256": sha,
                "source_files": {t: str((source_names or {}).get(t, ""))[:120] for t in TABLES},
                "note": "equivalent fluid from tables; time convention e^{+jwt}; values are the user's own, not checked against measurements"}
        (tmp / "meta.json").write_text(json.dumps(meta, indent=2))
        tmp.rename(target)
        _cache.clear()
        _lib_cache.clear()
        return {"name": name, "f_min": meta["f_min"], "f_max": meta["f_max"], "rows": meta["rows"], "warnings": warnings}


def add_plate(name, hole_diameter_m, perforation):
    """Keep a perforated plate (circular holes) as a library material: hole diameter in metres, perforation = open area / plate area
    (a fraction). The model is perforate.py's; the plate's thickness is set where it is used. Raises MaterialError."""
    import perforate
    with _lock:
        check_name(name)
        for label, v, (lo, hi), unit in (("hole diameter", hole_diameter_m, perforate.HOLE_DIAMETER_RANGE_M, "m"),
                                         ("perforation", perforation, perforate.PERFORATION_RANGE, "")):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise MaterialError(f"the {label} must be a number")
            if not lo <= v <= hi:
                shown = (lambda x: f"{x * 1000:g} mm") if unit else (lambda x: f"{x * 100:g}%")
                raise MaterialError(f"the {label} must be between {shown(lo)} and {shown(hi)}; got {shown(v)}")
        folder = USER_DIR / name
        tmp = USER_DIR / f".adding_{name}"
        USER_DIR.mkdir(exist_ok=True)
        if tmp.exists():
            for p in tmp.iterdir():
                p.unlink()
            tmp.rmdir()
        tmp.mkdir()
        meta = {"name": name, "kind": "perforated_plate", "added": time.strftime("%Y-%m-%d %H:%M:%S"),
                "hole_diameter_m": float(hole_diameter_m), "perforation": float(perforation),
                "note": "perforated plate, viscous hole model (perforate.py); the user's own values, not checked against measurements"}
        (tmp / "meta.json").write_text(json.dumps(meta, indent=2))
        tmp.rename(folder)
        _cache.clear()
        _lib_cache.clear()
        return {"name": name, "kind": "perforated_plate", "hole_diameter_m": meta["hole_diameter_m"], "perforation": meta["perforation"]}


def delete(name):
    """Remove a user material (only those in materials_user/). Raises MaterialError if there is no such material."""
    with _lock:
        if not isinstance(name, str) or name not in names():
            raise MaterialError(f'there is no user material "{name}"')
        folder = USER_DIR / name
        for p in folder.iterdir():
            p.unlink()
        folder.rmdir()
        _cache.clear()
        _lib_cache.clear()
        return {"name": name}


def meta(name):
    return json.loads((USER_DIR / name / "meta.json").read_text())


def tables(name):
    """The parsed tables of a user material. Raises MaterialError when the files changed on disk since they were added."""
    m = USER_DIR / name / "meta.json"
    if not m.is_file():
        raise MaterialError(f'there is no user material "{name}"')
    key = (name, m.stat().st_mtime_ns)
    if key in _cache:
        return _cache[key]
    info = meta(name)
    if info.get("kind", "tabulated") != "tabulated":
        raise MaterialError(f'"{name}" is a {info.get("kind")}, not a table material')
    texts = {}
    for t in TABLES:
        text = (USER_DIR / name / f"{t}.txt").read_text()
        if _sha(text) != info["sha256"][t]:
            raise MaterialError(f'the file {t}.txt of material "{name}" has changed since it was added; delete the material and add it again')
        texts[t] = text
    parsed, _ = check_tables(texts)
    _cache[key] = parsed
    return parsed


def properties(name, f):
    """(rho, K) as complex numbers at frequency f (Hz): the tables interpolated linearly. Raises MaterialError outside their range."""
    t = tables(name)
    fs = t["f"]
    if not (fs[0] * (1 - 1e-9) <= f <= fs[-1] * (1 + 1e-9)):
        raise MaterialError(f'{f:g} Hz is outside the tables of "{name}" ({fs[0]:g} to {fs[-1]:g} Hz); nothing is extrapolated')
    f = min(max(f, fs[0]), fs[-1])
    lo, hi = 0, len(fs) - 1
    while hi - lo > 1:                                 # the interval that holds f
        mid = (lo + hi) // 2
        if fs[mid] <= f:
            lo = mid
        else:
            hi = mid
    w = (f - fs[lo]) / (fs[hi] - fs[lo])
    val = lambda key: t[key][lo] + w * (t[key][hi] - t[key][lo])
    return complex(val("rho_real"), val("rho_imag")), complex(val("K_real"), val("K_imag"))


def box_properties(name, f, conjugate=False):
    """The material at frequency f in the form the box runner uses for a foam: {"X": None, "Zc", "k", "rho_c", "K_c", "in_range": True}
    (the same keys as run_box.db_properties). conjugate=True flips the sign of the imaginary parts (a diagnostic only)."""
    rho, K = properties(name, f)
    if conjugate:
        rho, K = rho.conjugate(), K.conjugate()
    return {"X": None, "Zc": cmath.sqrt(rho * K), "k": wave_number(rho, K, f), "rho_c": rho, "K_c": K, "in_range": True}


def wave_number(rho, K, f):
    """k = w sqrt(rho / K) for the e^{+jwt} convention (its imaginary part is negative for a loss)."""
    return 2 * math.pi * f * cmath.sqrt(rho / K)


# ------------------------------------------------------------------ the library, built-in and user materials together

def plate_label(d, p):
    return f"Perforated plate, {d * 1000:g} mm holes, {p * 100:g}% open (your plate)"


def load_library():
    """The materials library: materials_library.json (built-in) plus the user's own. A user table material is
    {"kind": "tabulated", "label", "user": True, "f_min", "f_max", "rows"}; a user plate is {"kind": "perforated_plate", "label",
    "user": True, "hole_diameter_m", "perforation"}. Remembered until a file changes (many calls per run)."""
    key = (str(LIBRARY_FILE), LIBRARY_FILE.stat().st_mtime_ns, str(USER_DIR), USER_DIR.stat().st_mtime_ns if USER_DIR.is_dir() else 0)
    if key in _lib_cache:
        return {k: dict(v) if isinstance(v, dict) else v for k, v in _lib_cache[key].items()}
    lib = json.loads(LIBRARY_FILE.read_text())
    for n in names():
        try:
            m = meta(n)
        except (OSError, ValueError):
            continue
        if m.get("kind", "tabulated") == "perforated_plate":
            lib[n] = {"kind": "perforated_plate", "user": True, "hole_diameter_m": m["hole_diameter_m"], "perforation": m["perforation"],
                      "label": plate_label(m["hole_diameter_m"], m["perforation"])}
        else:
            lib[n] = {"kind": "tabulated", "user": True, "f_min": m["f_min"], "f_max": m["f_max"], "rows": m["rows"],
                      "label": f"{n} (your table, {m['f_min']:g} to {m['f_max']:g} Hz)"}
    _lib_cache.clear()
    _lib_cache[key] = lib
    return {k: dict(v) if isinstance(v, dict) else v for k, v in lib.items()}


def describe():
    """The user materials as plain data for the page."""
    out = []
    for n in names():
        try:
            m = meta(n)
        except (OSError, ValueError):
            continue
        row = {"name": n, "kind": m.get("kind", "tabulated"), "added": m.get("added", "")}
        if row["kind"] == "perforated_plate":
            row.update({"hole_diameter_m": m["hole_diameter_m"], "perforation": m["perforation"]})
        else:
            row.update({"f_min": m["f_min"], "f_max": m["f_max"], "rows": m["rows"], "source_files": m.get("source_files", {})})
        out.append(row)
    return out
