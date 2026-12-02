import argparse
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from scipy.interpolate import Rbf
import plotly.graph_objects as go
import os

# 1. Setup Command Line Arguments
parser = argparse.ArgumentParser(description="Generate True 3D RF Heatmaps for multiple Rogue APs")
parser.add_argument("--input", required=True, help="Input CSV file (e.g., rogue_ap_hunt.csv)")
parser.add_argument("--output", required=True, help="Output filename prefix (e.g., scan_results)")
args = parser.parse_args()

# 2. Load the telemetry data
print(f"[*] Loading flight data from {args.input}...")
try:
    df = pd.read_csv(args.input)
except FileNotFoundError:
    print(f"[!] Error: {args.input} not found. Did you fly the mission?")
    exit(1)

# 3. Find all unique MAC addresses discovered
unique_aps = df['AP_Label'].unique()
print(f"[*] Discovered {len(unique_aps)} unique Access Points!")

# 4. Generate Maps for EACH Access Point
for ap in unique_aps:
    print(f"  -> Generating 3D spatial maps for MAC: {ap}...")
    
    ap_data = df[df['AP_Label'] == ap]
    
    if len(ap_data) < 10:
        print(f"     [!] Not enough data points to map {ap}. Skipping.")
        continue

    # Deduplicate coordinate points by taking the mean RSSI at each unique coordinate
    # to avoid singularity in the RBF matrix when fitting duplicates
    dedup = ap_data.groupby(['Latitude', 'Longitude', 'Altitude'])['RSSI_dBm'].mean().reset_index()
    
    lat = dedup['Latitude'].values
    lon = dedup['Longitude'].values
    alt = dedup['Altitude'].values
    rssi = dedup['RSSI_dBm'].values

    if len(dedup) < 5:
        print(f"     [!] Not enough unique data points for {ap}. Skipping.")
        continue

    # 4.1 Convert Spherical coordinates (Lat, Lon) to local Cartesian (meters)
    # to avoid coordinate scaling issues when interpolating with Altitude (meters)
    R = 6371000.0  # Earth radius in meters
    lat_center = lat.min()
    lon_center = lon.min()

    x_m = np.radians(lon - lon_center) * np.cos(np.radians(lat_center)) * R
    y_m = np.radians(lat - lat_center) * R
    z_m = alt

    # 4.2 Fit a 3D Radial Basis Function (Rbf) interpolator
    # We use multiquadric RBF with a small smoothing factor to handle simulated measurement noise
    rbf = Rbf(x_m, y_m, z_m, rssi, function='multiquadric', smooth=1.0)

    # 4.3 Evaluate the RBF on a 3D grid to locate the global peak
    grid_res = 40  # 40x40x40 grid is fast and sufficiently dense
    grid_x = np.linspace(x_m.min(), x_m.max(), grid_res)
    grid_y = np.linspace(y_m.min(), y_m.max(), grid_res)
    grid_z = np.linspace(z_m.min(), z_m.max(), grid_res)

    grid_x_mesh, grid_y_mesh, grid_z_mesh = np.meshgrid(grid_x, grid_y, grid_z, indexing='ij')
    grid_rssi = rbf(grid_x_mesh, grid_y_mesh, grid_z_mesh)

    # Locate the peak coordinate in the 3D grid
    max_idx = np.unravel_index(np.argmax(grid_rssi), grid_rssi.shape)
    est_x_m = grid_x_mesh[max_idx]
    est_y_m = grid_y_mesh[max_idx]
    est_z_m = grid_z_mesh[max_idx]
    est_rssi = grid_rssi[max_idx]

    # Convert peak coordinates back to Lat/Lon
    est_lon = lon_center + np.degrees(est_x_m / (R * np.cos(np.radians(lat_center))))
    est_lat = lat_center + np.degrees(est_y_m / R)
    est_alt = est_z_m

    print(f"     [+] Estimated 3D Peak: Lat: {est_lat:.6f}, Lon: {est_lon:.6f}, Alt: {est_alt:.1f}m (RSSI: {est_rssi:.1f} dBm)")

    safe_ap_name = ap.replace(":", "")

    # --- 2D HEATMAP (Slicing the 3D model at the estimated AP altitude) ---
    xi_m = np.linspace(x_m.min(), x_m.max(), 100)
    yi_m = np.linspace(y_m.min(), y_m.max(), 100)
    xi_mesh, yi_mesh = np.meshgrid(xi_m, yi_m)
    # Evaluate the RBF at the estimated altitude
    zi_slice = rbf(xi_mesh, yi_mesh, np.full_like(xi_mesh, est_alt))

    xi_lon = lon_center + np.degrees(xi_mesh / (R * np.cos(np.radians(lat_center))))
    yi_lat = lat_center + np.degrees(yi_mesh / R)

    plt.figure(figsize=(10, 8))
    contour = plt.contourf(xi_lon, yi_lat, zi_slice, levels=20, cmap='viridis')
    plt.colorbar(contour, label='RSSI (dBm)')
    
    # Plot actual flight path projected to 2D
    plt.scatter(ap_data['Longitude'].values, ap_data['Latitude'].values, c='red', s=10, label='Drone Flight Path')
    
    # Plot the estimated 3D peak projected to 2D
    plt.scatter(est_lon, est_lat, c='gold', marker='*', s=300, edgecolor='black', 
                label=f'Est. AP Location ({est_alt:.1f}m Alt, {est_rssi:.1f} dBm)')
    
    plt.title(f'2D RF Heatmap (Sliced at {est_alt:.1f}m Alt) - Target: {ap}')
    plt.xlabel('Longitude')
    plt.ylabel('Latitude')
    plt.legend()
    plt.savefig(f'{args.output}_{safe_ap_name}_2D.png')
    plt.close()

    # --- TRUE 3D INTERACTIVE FILE (Plotly HTML with Isosurface & Flight Path) ---
    # Convert drone's actual flight path points to local meters
    ap_x_m = np.radians(ap_data['Longitude'].values - lon_center) * np.cos(np.radians(lat_center)) * R
    ap_y_m = np.radians(ap_data['Latitude'].values - lat_center) * R
    ap_z_m = ap_data['Altitude'].values

    # Create the figure
    fig = go.Figure()

    # 1. Add 3D Volumetric Signal Cloud using Scatter3d
    # Evaluate RBF on a 20x20x20 grid to create a high-performance glowing cloud
    grid_res = 20
    grid_x = np.linspace(x_m.min(), x_m.max(), grid_res)
    grid_y = np.linspace(y_m.min(), y_m.max(), grid_res)
    grid_z = np.linspace(z_m.min(), z_m.max(), grid_res)
    grid_x_mesh, grid_y_mesh, grid_z_mesh = np.meshgrid(grid_x, grid_y, grid_z, indexing='ij')
    grid_rssi = rbf(grid_x_mesh, grid_y_mesh, grid_z_mesh)

    flat_x = grid_x_mesh.flatten()
    flat_y = grid_y_mesh.flatten()
    flat_z = grid_z_mesh.flatten()
    flat_rssi = grid_rssi.flatten()

    # Filter out extremely weak background noise to keep the cloud clean
    mask = flat_rssi > -80.0
    cloud_x = flat_x[mask]
    cloud_y = flat_y[mask]
    cloud_z = flat_z[mask]
    cloud_rssi = flat_rssi[mask]

    fig.add_trace(go.Scatter3d(
        x=cloud_x,
        y=cloud_y,
        z=cloud_z,
        mode='markers',
        marker=dict(
            size=4,
            color=cloud_rssi,
            colorscale='Viridis',
            opacity=0.15,
            colorbar=dict(title='RSSI (dBm)'),
            showscale=True
        ),
        name='Signal Strength Cloud'
    ))

    # 1.2 Add a horizontal 2D Heatmap slice plane at the estimated AP altitude
    slice_res = 50
    slice_x = np.linspace(x_m.min(), x_m.max(), slice_res)
    slice_y = np.linspace(y_m.min(), y_m.max(), slice_res)
    slice_x_mesh, slice_y_mesh = np.meshgrid(slice_x, slice_y)
    slice_z_mesh = np.full_like(slice_x_mesh, est_z_m)
    slice_rssi = rbf(slice_x_mesh, slice_y_mesh, slice_z_mesh)

    fig.add_trace(go.Surface(
        x=slice_x_mesh,
        y=slice_y_mesh,
        z=slice_z_mesh,
        surfacecolor=slice_rssi,
        colorscale='Viridis',
        opacity=0.5,
        showscale=False,
        name=f'Slice at {est_alt:.1f}m'
    ))

    # 2. Add the drone's actual flight path with color mapping for measured RSSI
    hover_text = [
        f"Lat: {la:.6f}<br>Lon: {lo:.6f}<br>Alt: {al:.1f}m<br>RSSI: {rs:.1f} dBm"
        for la, lo, al, rs in zip(ap_data['Latitude'], ap_data['Longitude'], ap_data['Altitude'], ap_data['RSSI_dBm'])
    ]

    fig.add_trace(go.Scatter3d(
        x=ap_x_m,
        y=ap_y_m,
        z=ap_z_m,
        mode='lines+markers',
        hovertext=hover_text,
        hoverinfo='text',
        marker=dict(
            size=3,
            color=ap_data['RSSI_dBm'].values,
            colorscale='Viridis',
            showscale=False,
            line=dict(color='red', width=0.5)
        ),
        line=dict(color='red', width=2),
        name='Drone Flight Path'
    ))

    # 3. Add the estimated AP location as a golden star
    ap_hover_text = [
        f"ESTIMATED AP POSITION<br>Lat: {est_lat:.6f}<br>Lon: {est_lon:.6f}<br>Alt: {est_alt:.1f}m<br>RSSI: {est_rssi:.1f} dBm"
    ]

    fig.add_trace(go.Scatter3d(
        x=[est_x_m], y=[est_y_m], z=[est_z_m],
        mode='markers',
        hovertext=ap_hover_text,
        hoverinfo='text',
        marker=dict(
            size=12,
            symbol='diamond',
            color='gold',
            line=dict(color='black', width=1)
        ),
        name='Estimated AP Position'
    ))

    fig.update_layout(
        title=f'3D Signal Topology and Flight Path - MAC: {ap}<br>Estimated Position: Lat: {est_lat:.6f}, Lon: {est_lon:.6f}, Alt: {est_alt:.1f}m',
        autosize=True,
        scene=dict(
            xaxis_title='Meters East from Launch',
            yaxis_title='Meters North from Launch',
            zaxis_title='Altitude (m)'
        ),
        margin=dict(l=0, r=0, b=0, t=80)
    )
    
    html_filename = f'{args.output}_{safe_ap_name}_3D_Interactive.html'
    fig.write_html(html_filename)
    print(f"     [+] Created interactive 3D file: {html_filename}")

print(f"\n[*] Mission Accomplished. All interactive 3D files saved with prefix '{args.output}'!")
