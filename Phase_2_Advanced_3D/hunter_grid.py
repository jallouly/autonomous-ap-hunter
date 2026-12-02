import asyncio
import socket
import time
import math
import yaml
import numpy as np
from mavsdk import System
from mavsdk.action import ActionError

# ─── Config ───────────────────────────────────────────────────────────────────

try:
    with open("config.yaml", "r") as f:
        config = yaml.safe_load(f)
except FileNotFoundError:
    print("[!] Error: config.yaml not found.")
    exit(1)

UDP_IP      = config['network']['udp_ip']
UDP_PORT    = config['network']['udp_port']
TAKEOFF_ALT = config['flight']['takeoff_alt']

# ─── Shared Position & RSSI State ─────────────────────────────────────────────

_pos = {
    "lat": None,
    "lon": None,
    "alt": None,   # absolute altitude (m)
    "ready": False
}

_rssi = {
    # Stores current RSSI readings: MAC address -> RSSI (int)
}

# ─── Earth Coordinate Helpers ──────────────────────────────────────────────────

R_EARTH = 6371000.0  # Earth's radius in meters

def latlon_to_meters(lat, lon, ref_lat, ref_lon):
    """Convert Lat/Lon coordinates to local meters relative to a reference coordinate."""
    x = math.radians(lon - ref_lon) * math.cos(math.radians(ref_lat)) * R_EARTH
    y = math.radians(lat - ref_lat) * R_EARTH
    return x, y

def meters_to_latlon(x, y, ref_lat, ref_lon):
    """Convert local meters to absolute Lat/Lon coordinates."""
    lon = ref_lon + math.degrees(x / (R_EARTH * math.cos(math.radians(ref_lat))))
    lat = ref_lat + math.degrees(y / R_EARTH)
    return lat, lon

def distance_3d(lat1, lon1, alt1, lat2, lon2, alt2):
    """Calculate the 3D straight-line distance between two GPS coordinates."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi    = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi/2)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(dlambda/2)**2
    dist_2d = R_EARTH * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return math.sqrt(dist_2d**2 + (alt2 - alt1)**2)

# ─── Single Telemetry Stream Owner ────────────────────────────────────────────

async def position_updater(drone):
    """
    THE ONLY coroutine that reads drone.telemetry.position().
    Writes every incoming packet into _pos immediately — no sleep inside the loop.
    Rate-limiting for UDP is handled separately in telemetry_sender().
    """
    async for pos in drone.telemetry.position():
        _pos["lat"]   = pos.latitude_deg
        _pos["lon"]   = pos.longitude_deg
        _pos["alt"]   = pos.absolute_altitude_m
        _pos["ready"] = True

async def telemetry_sender(sock):
    """
    Reads from _pos, forwards to the C++ engine at 1 Hz, and listens for
    the C++ engine's response over UDP containing real-time RSSI updates.
    """
    print(f"[TELEM] Sender/Receiver active to {UDP_IP}:{UDP_PORT} at 1 Hz")
    sock.setblocking(False)

    while True:
        # 1. Send telemetry to sniffer
        if _pos["ready"]:
            payload = f"LAT:{_pos['lat']:.6f}, LON:{_pos['lon']:.6f}, ALT:{_pos['alt']:.2f}m"
            try:
                sock.sendto(payload.encode(), (UDP_IP, UDP_PORT))
            except Exception as e:
                print(f"\n[TELEM] UDP Send error: {e}")

        # 2. Receive RSSI response report (drain all buffer packets)
        while True:
            try:
                data, addr = sock.recvfrom(1024)
                msg = data.decode()
                
                if msg == "NO_APS":
                    _rssi.clear()
                else:
                    new_rssi = {}
                    parts = msg.split(';')
                    for part in parts:
                        if ':' in part:
                            mac, val_str = part.rsplit(':', 1)
                            new_rssi[mac] = int(val_str)
                    _rssi.clear()
                    _rssi.update(new_rssi)
            except BlockingIOError:
                break
            except Exception as e:
                print(f"\n[TELEM] UDP Receive error: {e}")
                break

        await asyncio.sleep(1.0)

# ─── Waypoint Navigation ──────────────────────────────────────────────────────

async def goto_and_wait(drone, target_lat, target_lon, target_alt, timeout=45):
    """
    Commands the drone to a waypoint and polls _pos until arrival.
    Does NOT open its own telemetry stream — reads the shared _pos dict instead.
    """
    print(f"\n   -> Navigating to ({target_lat:.6f}, {target_lon:.6f}, {target_alt:.1f}m abs)")

    try:
        await drone.action.goto_location(target_lat, target_lon, target_alt, 0)
    except ActionError as e:
        print(f"   [!] Command rejected: {e}")
        return

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if _pos["ready"]:
            dist = distance_3d(
                _pos["lat"], _pos["lon"], _pos["alt"],
                target_lat,  target_lon,  target_alt
            )
            print(f"\r      Distance remaining: {dist:.1f}m    ", end="", flush=True)

            if dist < 2.5:
                print("\n      [+] Waypoint reached!")
                return

        await asyncio.sleep(0.5)

    print("\n      [!] Timeout — moving to next action.")

# ─── Gradient Estimation ──────────────────────────────────────────────────────

def estimate_3d_gradient(history):
    """
    Fits a local 3D linear regression model over the visited points:
    RSSI = b0 + g_x * X + g_y * Y + g_z * Z
    Returns the gradient vector (g_x, g_y, g_z) in dBm/m.
    """
    if len(history) < 4:
        return 0.0, 0.0, 0.0

    try:
        pts = np.array(history)
        X = pts[:, 0]
        Y = pts[:, 1]
        Z = pts[:, 2]
        RSSI = pts[:, 3]

        A = np.column_stack((X, Y, Z, np.ones_like(X)))
        beta, _, _, _ = np.linalg.lstsq(A, RSSI, rcond=None)
        return beta[0], beta[1], beta[2]
    except Exception as e:
        print(f"\n[GRAD] Error estimating gradient: {e}")
        return 0.0, 0.0, 0.0

# ─── Main Seeker Loop ─────────────────────────────────────────────────────────

async def run():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    try:
        drone = System()
        print("[*] Connecting to flight controller...")
        await drone.connect(system_address="udp://:14540")

        async for state in drone.core.connection_state():
            if state.is_connected:
                print("[*] Connected!")
                break

        print("[*] Waiting for GPS lock...")
        async for health in drone.telemetry.health():
            if health.is_global_position_ok and health.is_home_position_ok:
                print("[*] GPS lock acquired.")
                break

        print("[*] Letting EKF settle (3s)...")
        await asyncio.sleep(3)

        # Prime _pos and extract absolute starting references
        async for pos in drone.telemetry.position():
            _pos["lat"]    = pos.latitude_deg
            _pos["lon"]    = pos.longitude_deg
            _pos["alt"]    = pos.absolute_altitude_m
            _pos["ready"]  = True
            start_lat      = pos.latitude_deg
            start_lon      = pos.longitude_deg
            ref_alt        = pos.absolute_altitude_m
            break

        print(f"[*] Home Location: ({start_lat:.6f}, {start_lon:.6f}), Altitude Reference={ref_alt:.2f}m")

        # Start background UDP sender/receiver and position updater tasks
        asyncio.ensure_future(position_updater(drone))
        asyncio.ensure_future(telemetry_sender(sock))

        print("\n=== LAUNCHING DRONE ===")
        await drone.action.set_takeoff_altitude(TAKEOFF_ALT)
        await drone.action.arm()
        await drone.action.takeoff()

        print(f"[*] Climbing to {TAKEOFF_ALT}m...")
        await asyncio.sleep(12)

        print("[*] Holding position...")
        try:
            await drone.action.hold()
            await asyncio.sleep(2)
        except ActionError as e:
            print(f"[*] Mode switch warning: {e}")

        # ─── Phase 1: 3D Calibration Flight (Tetrahedron) ───
        print("\n=== INITIATING 3D CALIBRATION FLIGHT ===")
        print("[*] Gathering initial non-coplanar points for gradient math...")

        calibration_waypoints = [
            (0.0, 0.0, TAKEOFF_ALT),
            (4.0, 0.0, TAKEOFF_ALT),
            (0.0, 4.0, TAKEOFF_ALT),
            (0.0, 0.0, TAKEOFF_ALT + 4.0)
        ]

        calibration_history = []

        for dx, dy, dz in calibration_waypoints:
            target_lat, target_lon = meters_to_latlon(dx, dy, start_lat, start_lon)
            target_alt = ref_alt + dz
            await goto_and_wait(drone, target_lat, target_lon, target_alt)
            
            # Hover to ensure we capture the RSSI feedback
            print(f"   [+] Hovering to sample RSSI at local relative offset: ({dx:.1f}m, {dy:.1f}m, {dz:.1f}m)")
            await asyncio.sleep(3.0)

            if _rssi:
                # Target the strongest AP found
                temp_target = max(_rssi, key=_rssi.get)
                rssi_val = _rssi[temp_target]
                calibration_history.append((dx, dy, dz, rssi_val))
                print(f"   [+] Sampled MAC {temp_target} | RSSI: {rssi_val} dBm")
            else:
                print("   [!] No RSSI signals detected yet. Continuing calibration flight...")

        # Select the target AP to hunt based on calibration findings
        if _rssi:
            target_ap_mac = max(_rssi, key=_rssi.get)
        elif calibration_history:
            target_ap_mac = max(_rssi, key=_rssi.get) # Fallback to strongest
        else:
            print("[!] No signals detected during calibration. Waiting for AP signal...")
            while not _rssi:
                await asyncio.sleep(1.0)
            target_ap_mac = max(_rssi, key=_rssi.get)

        print(f"\n=== AP SELECTION: HUNTING TARGET MAC: {target_ap_mac} ===\n")

        # ─── Phase 2: Gradient-Ascent Search Loop ───
        step_size = 4.0       # Step size in meters
        max_steps = 40        # Guard rails to prevent infinite search
        min_step_size = 0.8   # Minimum search step threshold
        local_radius = 15.0   # Radius in meters for linear model updates

        history = []
        best_rssi = -100
        best_pos = None

        print("=== COMMENCING AUTONOMOUS GRADIENT ASCENT ===")
        for step in range(max_steps):
            if not _pos["ready"]:
                await asyncio.sleep(1.0)
                continue

            curr_lat, curr_lon, curr_alt_abs = _pos["lat"], _pos["lon"], _pos["alt"]
            curr_x, curr_y = latlon_to_meters(curr_lat, curr_lon, start_lat, start_lon)
            curr_z = curr_alt_abs - ref_alt

            curr_rssi = _rssi.get(target_ap_mac, -100)
            print(f"\nStep {step + 1}/{max_steps} | Relative Position: ({curr_x:.1f}m, {curr_y:.1f}m, {curr_z:.1f}m) | RSSI: {curr_rssi} dBm")

            history.append((curr_x, curr_y, curr_z, curr_rssi))

            if curr_rssi > best_rssi:
                best_rssi = curr_rssi
                best_pos = (curr_x, curr_y, curr_z)

            # Filter path history to local neighborhood points
            local_pts = []
            for hx, hy, hz, hr in history:
                dist = math.sqrt((hx - curr_x)**2 + (hy - curr_y)**2 + (hz - curr_z)**2)
                if dist <= local_radius:
                    local_pts.append((hx, hy, hz, hr))

            # Estimate gradient vector
            gx, gy, gz = estimate_3d_gradient(local_pts)
            g_mag = math.sqrt(gx**2 + gy**2 + gz**2)
            print(f"   -> Gradient Estimate: [{gx:.3f}, {gy:.3f}, {gz:.3f}] | Magnitude: {g_mag:.3f} dBm/m")

            # Check termination criteria
            if step_size < min_step_size:
                print(f"   [+] Target Located: Step size {step_size:.2f}m is below threshold ({min_step_size}m).")
                break

            if curr_rssi > -35:
                print(f"   [+] Target Located: Signal is extremely strong ({curr_rssi} dBm).")
                break

            if g_mag < 0.05 and len(local_pts) >= 4:
                print("   [+] Target Located: Signal gradient is flat (local peak achieved).")
                break

            # Handle overshoot (RSSI decreases significantly below local best)
            if curr_rssi < best_rssi - 4:
                step_size = max(step_size * 0.5, 0.5)
                print(f"   [!] Overshot! Reducing step size to {step_size:.2f}m and returning to best position.")
                target_lat, target_lon = meters_to_latlon(best_pos[0], best_pos[1], start_lat, start_lon)
                target_alt = ref_alt + best_pos[2]
                await goto_and_wait(drone, target_lat, target_lon, target_alt)
                continue

            # Compute next step direction
            if g_mag == 0.0:
                print("   [!] Zero gradient. Taking random probing step.")
                dx = (np.random.rand() - 0.5) * step_size
                dy = (np.random.rand() - 0.5) * step_size
                dz = (np.random.rand() - 0.5) * step_size
            else:
                dx = (gx / g_mag) * step_size
                dy = (gy / g_mag) * step_size
                dz = (gz / g_mag) * step_size

            # Constrain step to safety flight envelope
            next_x = curr_x + dx
            next_y = curr_y + dy
            next_z = curr_z + dz

            next_z = max(3.0, min(next_z, 30.0))  # Altitude envelope: 3m - 30m
            
            dist_from_takeoff = math.sqrt(next_x**2 + next_y**2)
            if dist_from_takeoff > 80.0:
                scale = 80.0 / dist_from_takeoff
                next_x *= scale
                next_y *= scale
                print("   [!] Flight boundary constraint triggered: capping radius to 80m.")

            target_lat, target_lon = meters_to_latlon(next_x, next_y, start_lat, start_lon)
            target_alt = ref_alt + next_z
            
            await goto_and_wait(drone, target_lat, target_lon, target_alt)

        print("\n=== TARGET AP PINPOINTED ===")
        print(f"Estimated Coordinates: Lat: {_pos['lat']:.6f}, Lon: {_pos['lon']:.6f}, Alt: {_pos['alt'] - ref_alt:.1f}m relative")
        await asyncio.sleep(2)

        print("\n=== RETURNING TO LAUNCH ===")
        await drone.action.return_to_launch()

        print("[*] Waiting for landing...")
        while True:
            if _pos["ready"] and _pos["alt"] < ref_alt + 0.5:
                print("[*] Landed.")
                break
            await asyncio.sleep(1)

    finally:
        sock.close()
        print("[*] Socket closed.")


if __name__ == "__main__":
    asyncio.run(run())
