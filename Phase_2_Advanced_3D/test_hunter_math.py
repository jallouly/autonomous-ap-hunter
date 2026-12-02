import math
import pytest
from hunter_grid import distance_3d, latlon_to_meters, meters_to_latlon, estimate_3d_gradient

def test_zero_distance():
    """Test that calculating the distance to the exact same point yields 0."""
    dist = distance_3d(47.398, 8.546, 10.0, 47.398, 8.546, 10.0)
    assert math.isclose(dist, 0.0, abs_tol=0.1), f"Expected 0.0, got {dist}"

def test_vertical_movement_only():
    """Test that moving perfectly straight up 15 meters registers as a 15m distance."""
    # Same Lat/Lon, but altitude goes from 10.0 to 25.0
    dist = distance_3d(47.398, 8.546, 10.0, 47.398, 8.546, 25.0)
    assert math.isclose(dist, 15.0, abs_tol=0.1), f"Expected 15.0, got {dist}"

def test_horizontal_haversine():
    """Test standard 2D Haversine math. 0.0001 degrees of latitude is ~11.1 meters."""
    dist = distance_3d(47.3980, 8.546, 10.0, 47.3981, 8.546, 10.0)
    # Using a 0.2m tolerance because the Earth isn't a perfect sphere
    assert math.isclose(dist, 11.1, abs_tol=0.2), f"Expected ~11.1, got {dist}"

def test_full_3d_pythagorean():
    """Test the combination of Haversine and altitude using the Pythagorean theorem."""
    # Moving 11.1m horizontally (0.0001 lat) and 10m vertically.
    # $a^2 + b^2 = c^2$ -> $11.1^2 + 10^2$ = 123.21 + 100 = 223.21. 
    # $\sqrt{223.21} \approx 14.94$ meters.
    dist = distance_3d(47.3980, 8.546, 10.0, 47.3981, 8.546, 20.0)
    assert math.isclose(dist, 14.94, abs_tol=0.2), f"Expected ~14.94, got {dist}"

def test_coordinate_conversion_roundtrip():
    """Test that converting Lat/Lon to meters and back yields the original coordinate."""
    ref_lat, ref_lon = 47.3980, 8.5460
    lat, lon = 47.3985, 8.5465
    
    x, y = latlon_to_meters(lat, lon, ref_lat, ref_lon)
    lat_back, lon_back = meters_to_latlon(x, y, ref_lat, ref_lon)
    
    assert math.isclose(lat, lat_back, abs_tol=1e-7)
    assert math.isclose(lon, lon_back, abs_tol=1e-7)

def test_latlon_to_meters_known_distance():
    """Test that 0.0001 degrees of latitude converts to ~11.1 meters (North direction)."""
    ref_lat, ref_lon = 47.3980, 8.5460
    lat, lon = 47.3981, 8.5460
    
    x, y = latlon_to_meters(lat, lon, ref_lat, ref_lon)
    
    assert math.isclose(x, 0.0, abs_tol=1e-3)
    assert math.isclose(y, 11.1, abs_tol=0.2)  # ~11.1 meters

def test_estimate_3d_gradient_linear():
    """Test gradient estimation with a perfect linear RSSI field: RSSI = -50 + 2*X - 3*Y + 4*Z"""
    history = [
        (0.0, 0.0, 0.0, -50.0),
        (2.0, 0.0, 0.0, -46.0), # X increased by 2 -> RSSI increased by 4 -> gx = 2
        (0.0, 2.0, 0.0, -56.0), # Y increased by 2 -> RSSI decreased by 6 -> gy = -3
        (0.0, 0.0, 2.0, -42.0), # Z increased by 2 -> RSSI increased by 8 -> gz = 4
    ]
    
    gx, gy, gz = estimate_3d_gradient(history)
    
    assert math.isclose(gx, 2.0, abs_tol=1e-5)
    assert math.isclose(gy, -3.0, abs_tol=1e-5)
    assert math.isclose(gz, 4.0, abs_tol=1e-5)

def test_estimate_3d_gradient_insufficient_data():
    """Test that estimate_3d_gradient returns (0, 0, 0) if history has fewer than 4 points."""
    gx, gy, gz = estimate_3d_gradient([(0.0, 0.0, 0.0, -50.0)])
    assert gx == 0.0 and gy == 0.0 and gz == 0.0
