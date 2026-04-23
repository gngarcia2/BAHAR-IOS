"""
BAHAR Preprocessing Script v2
==============================
Reads NCR 100-year flood depth shapefiles (all tiles), rasterizes to a
high-resolution binary grid, and writes the header JSON + binary .bin file
used by the BAHAR AR app.

Improvements over v1:
  - Reads directly from extracted shapefile folder (no ZIP required)
  - Auto-detects which tiles overlap the target bounds
  - 2x finer grid resolution (0.00005 deg = ~5.5 m cells vs 11 m)
  - Expanded bounds to cover broader Quezon City area around UP Diliman

Requirements:
    pip install pyshp pyproj

Input:  Extracted NCR shapefile folder (set SHP_DIR below)
Output: upd_flood.bin + upd_flood_header.json  (set OUTPUT_DIR below)
"""

import os, json, struct, math, array
import shapefile
import pyproj

# ── Paths ─────────────────────────────────────────────────────────────────────

SHP_DIR = (
    r"c:/Users/ADMIN/OneDrive/Desktop/BAHAR IOS/BAHAR - IOS/data"
    r"/NCR_Flood Depth(100year)-20260423T033922Z-3-001"
    r"/NCR_Flood Depth(100year)"
)

OUTPUT_DIR = r"c:/Users/ADMIN/OneDrive/Desktop/BAHAR IOS/BAHAR - IOS/data"

# ── Grid configuration ────────────────────────────────────────────────────────
# Expanded bounds: UP Diliman campus + surrounding Quezon City buffer
BOUNDS = {
    "west":  121.020,   # extended 2 km west of original
    "south": 14.610,    # extended 2 km south
    "east":  121.110,   # extended 1.5 km east
    "north": 14.700,    # extended 2 km north
}

# 0.00005 deg ≈ 5.5 m at this latitude — double the previous 0.0001 deg / 11 m
CELL_DEG = 0.00005

# Depth quantisation: 0.01 m (1 cm) — matches source data precision
STEP = 0.01

# ── Derived grid dimensions ────────────────────────────────────────────────────
cols = round((BOUNDS["east"]  - BOUNDS["west"])  / CELL_DEG)
rows = round((BOUNDS["north"] - BOUNDS["south"]) / CELL_DEG)
print(f"Grid: {cols} cols × {rows} rows = {cols*rows:,} cells")
print(f"Cell size: {CELL_DEG} deg ~"
      f"{CELL_DEG * math.cos(math.radians((BOUNDS['south']+BOUNDS['north'])/2)) * 111320:.1f} m (E-W)")
print(f"Coverage: {(BOUNDS['east']-BOUNDS['west'])*111320*math.cos(math.radians(14.65)):.1f} m x "
      f"{(BOUNDS['north']-BOUNDS['south'])*110540:.1f} m")
print(f"Expected output: {cols*rows*2/1024/1024:.2f} MB binary\n")

depth_grid = [0] * (cols * rows)   # Uint16 values; 0 = no flood

# ── Coordinate tools ──────────────────────────────────────────────────────────
to_wgs84  = pyproj.Transformer.from_crs("EPSG:32651", "EPSG:4326", always_xy=True)
to_utm    = pyproj.Transformer.from_crs("EPSG:4326",  "EPSG:32651", always_xy=True)

# Pre-compute bounds in UTM for fast tile/polygon rejection
utm_w, utm_s = to_utm.transform(BOUNDS["west"],  BOUNDS["south"])
utm_e, utm_n = to_utm.transform(BOUNDS["east"],  BOUNDS["north"])

def latlon_to_cell(lon, lat):
    col = int((lon - BOUNDS["west"])  / CELL_DEG)
    row = int((BOUNDS["north"] - lat) / CELL_DEG)
    return col, row

# ── Point-in-polygon (ray casting) ───────────────────────────────────────────
def point_in_polygon(px, py, pts):
    n = len(pts)
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if ((yi > py) != (yj > py)) and \
           (px < (xj - xi) * (py - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside

# ── Discover tiles ────────────────────────────────────────────────────────────
all_tiles = []
for name in os.listdir(SHP_DIR):
    if name.endswith(".shp") and name.startswith("100yr_FD_clipped_"):
        tile = name[len("100yr_FD_clipped_"):-4]
        all_tiles.append(tile)
all_tiles.sort()
print(f"Found {len(all_tiles)} tiles: {all_tiles}\n")

# ── Process each tile ─────────────────────────────────────────────────────────
total_kept = 0

for tile in all_tiles:
    path = os.path.join(SHP_DIR, f"100yr_FD_clipped_{tile}")
    sf   = shapefile.Reader(path)

    # Quick tile-level bbox check (UTM)
    tb = sf.bbox
    if tb[2] < utm_w or tb[0] > utm_e or tb[3] < utm_s or tb[1] > utm_n:
        print(f"Tile {tile}: skipped (outside bounds)")
        continue

    records = sf.records()
    total   = len(records)
    print(f"Tile {tile}: {total:,} records — processing…", flush=True)

    kept = 0
    for i, (shape_rec, record) in enumerate(zip(sf.iterShapes(), sf.iterRecords())):
        if i % 100_000 == 0 and i > 0:
            print(f"  {i:,}/{total:,} (kept {kept:,})", end="\r", flush=True)

        # Skip zero-depth polygons
        depth = float(record["Var"])
        if depth <= 0:
            continue

        # Polygon bbox in UTM — fast reject
        bbox = shape_rec.bbox
        if bbox[2] < utm_w or bbox[0] > utm_e or bbox[3] < utm_s or bbox[1] > utm_n:
            continue

        q_val = min(int(round(depth / STEP)), 65535)

        # Process each ring
        parts = list(shape_rec.parts) + [len(shape_rec.points)]
        for pi in range(len(parts) - 1):
            ring_utm = shape_rec.points[parts[pi]:parts[pi+1]]
            ring_wgs = [to_wgs84.transform(x, y) for x, y in ring_utm]

            lons = [p[0] for p in ring_wgs]
            lats = [p[1] for p in ring_wgs]

            r_w = max(min(lons), BOUNDS["west"])
            r_e = min(max(lons), BOUNDS["east"])
            r_s = max(min(lats), BOUNDS["south"])
            r_n = min(max(lats), BOUNDS["north"])

            if r_w >= r_e or r_s >= r_n:
                continue

            col_min, row_min = latlon_to_cell(r_w, r_n)
            col_max, row_max = latlon_to_cell(r_e, r_s)
            col_min = max(0, col_min)
            col_max = min(cols - 1, col_max)
            row_min = max(0, row_min)
            row_max = min(rows - 1, row_max)

            for row in range(row_min, row_max + 1):
                lat_c = BOUNDS["north"] - (row + 0.5) * CELL_DEG
                for col in range(col_min, col_max + 1):
                    lon_c = BOUNDS["west"] + (col + 0.5) * CELL_DEG
                    if point_in_polygon(lon_c, lat_c, ring_wgs):
                        idx = row * cols + col
                        if q_val > depth_grid[idx]:
                            depth_grid[idx] = q_val
                            kept += 1

    total_kept += kept
    print(f"  Tile {tile}: done — {kept:,} cells written")

print(f"\nTotal flooded cells: {total_kept:,} / {cols*rows:,} "
      f"({100*total_kept/(cols*rows):.1f}%)")

# ── Write binary ──────────────────────────────────────────────────────────────
bin_path = os.path.join(OUTPUT_DIR, "upd_flood.bin")
arr = array.array('H', depth_grid)   # Uint16, little-endian on all modern platforms
with open(bin_path, 'wb') as f:
    arr.tofile(f)
size_kb = os.path.getsize(bin_path) / 1024
print(f"\nBinary written: {bin_path}  ({size_kb:.0f} KB)")

# ── Write header ──────────────────────────────────────────────────────────────
header = {
    "bounds":   BOUNDS,
    "cols":     cols,
    "rows":     rows,
    "cellDeg":  CELL_DEG,
    "step":     STEP,
    "dtype":    "uint16-le",
    "dataFile": "upd_flood.bin",
    "encoding": f"uint16 LE - value x {STEP} = depth_metres; 0 = no flood",
}
hdr_path = os.path.join(OUTPUT_DIR, "upd_flood_header.json")
with open(hdr_path, "w") as f:
    json.dump(header, f, indent=2)
print(f"Header written: {hdr_path}")

# ── Stats ─────────────────────────────────────────────────────────────────────
nz = [v for v in depth_grid if v > 0]
if nz:
    print(f"\nDepth stats:")
    print(f"  Min: {min(nz) * STEP:.2f} m")
    print(f"  Max: {max(nz) * STEP:.2f} m")
    print(f"  Unique values: {len(set(nz)):,}")
print(f"\nDone. Drag upd_flood.bin + upd_flood_header.json into your app's /data folder.")
