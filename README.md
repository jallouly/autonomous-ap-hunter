# Autonomous AP Hunter: 3D Rogue Access Point Mapping by Drone (SITL)

A simulated drone that flies a 3D search pattern, listens for Wi-Fi signal strength and maps where a rogue access point (AP) is hiding.

![Python](https://img.shields.io/badge/Python-3.12-blue) ![C++](https://img.shields.io/badge/C%2B%2B-yaml--cpp-00599C) ![PX4](https://img.shields.io/badge/PX4%20%2F%20Gazebo-SITL-orange) ![MAVSDK](https://img.shields.io/badge/MAVSDK-flight%20control-lightgrey) ![pytest](https://img.shields.io/badge/tested%20with-pytest-green)

<p align="center">
  <img src="Phase_2_Advanced_3D/scan_results_7ccdd1a01b21_2D.png" width="640" alt="2D RF heatmap with the drone flight path and the estimated AP location">
  <br><em>RSSI heatmap built from flight telemetry: red dots are the drone's waypoints and the star is the estimated AP location.</em>
</p>

## Why
Rogue AP hunting is usually done by walking around a 2D floor plan with a laptop. That misses height (multi-storey buildings, rooftops, outdoor sites) and it's slow. This project tests whether a drone can sweep a 3D volume on its own and turn signal readings into a location estimate.

## How it works
```
 PX4 + Gazebo (SITL)                       C++ engine (mock_sniffer)
 ┌───────────────────┐   MAVSDK            ┌───────────────────────┐
 │  simulated drone  │◄────────────┐       │ UDP RSSI telemetry    │
 └───────────────────┘             │       │ bounds-checked parser │
                                   │       └──────────┬────────────┘
                          hunter_grid.py ◄────────────┘  UDP
                          (multi-altitude sweep,
                           waypoint checks)
                                   │  CSV log
                                   ▼
                          generate_heatmap.py
                          (SciPy interpolation → 2D / 3D maps)
```

- **3D flight:** `hunter_grid.py` sweeps the area at several altitudes (e.g. 5, 10 and 15 m). It confirms each waypoint was reached and has timeouts so the drone never hangs.
- **Memory-safe C++ engine:** `mock_sniffer.cpp` streams signal telemetry over UDP. It is hardened against buffer overflows and malformed or injected packets.
- **One config file:** `config.yaml` drives both the Python flight controller and the C++ engine, so ports and the scan area can change without recompiling.
- **Tested math:** the navigation and Haversine distance calculations are covered by `test_hunter_math.py` (pytest).
- **Data science:** `scipy.interpolate` turns scattered readings into continuous 2D heatmaps and interactive 3D surfaces (Plotly). Pandas tracks several APs in one flight.

## Project layout
| Folder | What it is |
|---|---|
| `Phase_1_Basic_Simulation/` | First proof of concept: MAVSDK link, a flat 2D grid and scatter plots. Kept to show how the project evolved. |
| `Phase_2_Advanced_3D/` | Current version: 3D sweep, config file, hardened C++ engine, pytest suite, interpolated heatmaps. |

## Run it (Phase 2)
Start the PX4/Gazebo simulator first, then from `Phase_2_Advanced_3D/`:

```bash
# Terminal 1: C++ telemetry engine
g++ -O2 -o mock_sniffer mock_sniffer.cpp -lyaml-cpp
./mock_sniffer

# Terminal 2: autonomous flight
python3 hunter_grid.py
```

After landing, build the maps from the CSV log:

```bash
python3 generate_heatmap.py --input rogue_ap_hunt.csv --output scan_results
```

This writes `scan_results_<AP>_2D.png` and `scan_results_<AP>_3D_Interactive.html` for each AP found.

Run the tests:

```bash
pytest test_hunter_math.py
```

## Roadmap
**Phase 3: better algorithms (simulation)**
- [ ] **Dynamic discovery:** detect and track unknown signals instead of a target preset in `config.yaml`.
- [ ] **Gradient-ascent pathfinding:** replace the fixed grid with a flight path that climbs toward the strongest signal in real time.
- [ ] **RF obstacles:** simulate walls and interference to stress-test the interpolation.

**Phase 4: real hardware**
- [ ] Port to a Raspberry Pi Zero W on a real drone, replacing the mock engine with a root-privileged `libpcap` capture of 802.11 beacon frames in monitor mode.

## Author
**Mohamed Aziz Jallouli**, Cyber Security Engineering student at Xiamen University Malaysia. Interested in drone, RF and OT/ICS security.
[LinkedIn](https://www.linkedin.com/in/mohamed-aziz-jallouli) · [GitHub](https://github.com/jallouly)
