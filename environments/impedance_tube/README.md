# Impedance tube environment (fixed geometry)

The dimensions and microphone positions come from a tube project supplied by an engineer (the original folder,
`ImpedanceTubeDigital/`, was only read, never changed, and is not part of this repository). Ampwave builds the tube itself as a Gmsh cylinder (`tube_env.py`).

| Item | Value |
|---|---|
| Shape | circular air tube, axis along y, y = 0 to 0.4638 m, radius 19.9 mm (diameter 39.8 mm) |
| Groups | `air` (volume), `inlet` (y = 0), `termination` (y = 0.4638 m), `wall` |
| Boundaries | inlet: pressure (default 1 Pa); wall and termination: rigid (nothing assigned) |
| Microphones | on the axis at y = 0.26464 m and 0.29639 m (spacing 31.75 mm); sample position = termination |
| Air | density 1.204 kg/m3, bulk modulus 141,855 Pa (c = 343.2 m/s) |
| Contents | empty (no sample yet): absorption must be 0 |
