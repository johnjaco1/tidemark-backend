from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Dict, Any
import zipfile
import io
import csv
import datetime as dt
from collections import defaultdict
import time
import random

app = FastAPI()

# -------------------------------------------------------------------------
# CORS – required for your Next.js frontend (localhost:3000)
# -------------------------------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -------------------------------------------------------------------------
# AIS Simulation Configuration
# -------------------------------------------------------------------------
AIS_ZIP_PATH = "AIS_2024_03_14.zip"
MAX_VESSELS = 30
MAX_FRAMES = 300
MAX_HOURS = 2

# GULF OF MEXICO REGION (clean)
LAT_MIN, LAT_MAX = 23, 31
LON_MIN, LON_MAX = -97, -82

AIS_SIMULATION_FRAMES: List[Dict[str, Any]] = []
AIS_SIMULATION_CENTER: Dict[str, float] = {"lat": 27.0, "lon": -90.0}
AIS_LOADED_OK = False

CURRENT_AIS_FRAME = 0


# -------------------------------------------------------------------------
# Helpers
# -------------------------------------------------------------------------
def map_ais_type(code: str) -> str:
    try:
        code = int(code)
    except:
        return "Unknown"
    if 20 <= code <= 29: return "Wing In Ground"
    if 30 <= code <= 39: return "Fishing"
    if 40 <= code <= 49: return "High-Speed Craft"
    if 50 <= code <= 59: return "Pilot / Tug / Port"
    if 60 <= code <= 69: return "Passenger"
    if 70 <= code <= 79: return "Cargo"
    if 80 <= code <= 89: return "Tanker"
    if 90 <= code <= 99: return "Other"
    return "Unknown"


def parse_float(v, default=0.0):
    try:
        return float(v)
    except:
        return default


# -------------------------------------------------------------------------
# THREAT INJECTION ENGINE
# -------------------------------------------------------------------------
def inject_threats(frames: List[Dict[str, Any]]):
    """
    Adds realistic illicit behaviors into real AIS historical frames.
    Behaviors include:
    - AIS disable events
    - Spoofed jump events
    - Speed spikes
    - Random dark vessels
    - 2 planned high-risk threats per hour
    """
    if not frames:
        return frames

    enhanced = []
    rng = random.Random(42)  # deterministic for repeatability

    # Pick vessels that will be "threat vessels" for the day
    sample_vessels = list({v["id"] for f in frames for v in f["vessels"]})
    rng.shuffle(sample_vessels)

    high_risk_targets = set(sample_vessels[:4])  # 4 vessels total → ~2 per hour
    spoof_targets = set(sample_vessels[4:6])
    dark_targets = set(sample_vessels[6:10])

    for frame_index, frame in enumerate(frames):
        ts = frame["timestamp"]
        new_vessels = []

        for vessel in frame["vessels"]:
            v = vessel.copy()

            # -----------------------------
            # 1. High-Risk AIS disablement
            # -----------------------------
            if v["id"] in high_risk_targets:
                if frame_index % 5 == 0:  # every ~10 minutes in real time
                    v["ais_active"] = False
                    v["confidence"] = 0.65

            # -----------------------------
            # 2. Spoofed position jumps
            # -----------------------------
            if v["id"] in spoof_targets:
                if frame_index % 7 == 0:
                    v["lat"] += rng.uniform(0.15, 0.45)
                    v["lon"] += rng.uniform(0.15, 0.45)
                    v["confidence"] = 0.55

            # -----------------------------
            # 3. Dark vessels (stealth mode)
            # -----------------------------
            if v["id"] in dark_targets:
                if rng.random() < 0.20:  # 20% chance each frame
                    v["ais_active"] = False

            # -----------------------------
            # 4. Speed anomaly
            # -----------------------------
            if rng.random() < 0.04:
                v["speed"] = v.get("speed", 0) * rng.uniform(1.5, 3.5)

            new_vessels.append(v)

        enhanced.append({
            "timestamp": ts,
            "vessels": new_vessels
        })

    return enhanced


# -------------------------------------------------------------------------
# AIS Loader (uses real historical data)
# -------------------------------------------------------------------------
def load_ais_simulation():
    global AIS_SIMULATION_FRAMES, AIS_SIMULATION_CENTER, AIS_LOADED_OK

    frames_by_timestamp = defaultdict(dict)
    static_vessels = {}

    try:
        with zipfile.ZipFile(AIS_ZIP_PATH) as z:
            name = z.namelist()[0]
            with z.open(name) as f:
                stream = io.TextIOWrapper(f, encoding="utf-8")
                reader = csv.DictReader(stream)

                for row in reader:
                    mmsi = row.get("MMSI")
                    if not mmsi:
                        continue

                    if mmsi not in static_vessels and len(static_vessels) >= MAX_VESSELS:
                        continue

                    ts_str = row.get("BaseDateTime")
                    if not ts_str:
                        continue

                    try:
                        ts = dt.datetime.fromisoformat(ts_str)
                    except:
                        continue

                    if ts.hour >= MAX_HOURS:
                        break

                    lat = parse_float(row.get("LAT"))
                    lon = parse_float(row.get("LON"))

                    # GULF FILTER (no inland junk)
                    if not (LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX):
                        continue

                    sog = parse_float(row.get("SOG"))
                    hdg = parse_float(row.get("Heading"))
                    vessel_type_code = row.get("VesselType")
                    length = parse_float(row.get("Length"))
                    name_v = row.get("VesselName") or None

                    if mmsi not in static_vessels:
                        static_vessels[mmsi] = {
                            "id": mmsi,
                            "name": name_v,
                            "length": length,
                            "vessel_type": map_ais_type(vessel_type_code),
                        }

                    frame_key = ts.strftime("%Y-%m-%dT%H:%M")

                    frames_by_timestamp[frame_key][mmsi] = {
                        "id": mmsi,
                        "lat": lat,
                        "lon": lon,
                        "vessel_type": map_ais_type(vessel_type_code),
                        "confidence": 0.95,
                        "length": length,
                        "ais_active": True,
                        "name": name_v,
                        "flag": None,
                        "speed": sog,
                        "heading": hdg,
                    }

        timestamps = sorted(frames_by_timestamp.keys())
        frames = []
        all_lats, all_lons = [], []

        for ts_key in timestamps:
            states = list(frames_by_timestamp[ts_key].values())
            if not states:
                continue

            frames.append({
                "timestamp": ts_key,
                "vessels": states,
            })

            for vs in states:
                all_lats.append(vs["lat"])
                all_lons.append(vs["lon"])

            if len(frames) >= MAX_FRAMES:
                break

        if frames:
            # Apply threat injection here
            AIS_SIMULATION_FRAMES = inject_threats(frames)

            AIS_SIMULATION_CENTER = {
                "lat": sum(all_lats) / len(all_lats),
                "lon": sum(all_lons) / len(all_lons),
            }
            AIS_LOADED_OK = True
        else:
            AIS_LOADED_OK = False

    except Exception as e:
        print("AIS load error:", e)
        AIS_LOADED_OK = False


# Run loader at startup
load_ais_simulation()

# -------------------------------------------------------------------------
# HEALTH CHECK
# -------------------------------------------------------------------------
@app.get("/")
def root():
    return {
        "service": "Tidemark Intelligence API",
        "ais_loaded": AIS_LOADED_OK,
        "frames": len(AIS_SIMULATION_FRAMES),
    }

# -------------------------------------------------------------------------
# MOCK DETECTIONS (unchanged)
# -------------------------------------------------------------------------
@app.get("/api/detections")
def get_detections():
    vessels = [
        {
            "id": "IRAN_TANKER_001",
            "lat": 25.1234,
            "lon": 56.4321,
            "vessel_type": "Tanker",
            "confidence": 0.97,
            "length": 180,
            "ais_active": False,
            "name": None,
            "flag": "Iran",
        },
        {
            "id": "CARGO_4521",
            "lat": 25.2234,
            "lon": 56.5321,
            "vessel_type": "Cargo",
            "confidence": 0.94,
            "length": 220,
            "ais_active": True,
            "name": "AL BAHAR EXPRESS",
            "flag": "UAE",
        },
        {
            "id": "UNKNOWN_VSL_77",
            "lat": 25.1988,
            "lon": 56.4888,
            "vessel_type": "Fishing",
            "confidence": 0.80,
            "length": 55,
            "ais_active": False,
            "name": None,
            "flag": None,
        },
    ]

    anomalies = [v for v in vessels if not v["ais_active"]]

    return {
        "total_detections": len(vessels),
        "high_confidence_count": len([v for v in vessels if v["confidence"] >= 0.90]),
        "anomalies": anomalies,
        "vessels": vessels,
    }

# -------------------------------------------------------------------------
# FULL SIMULATION FETCH
# -------------------------------------------------------------------------
@app.get("/api/ais_simulation")
def get_ais_simulation():
    if not AIS_LOADED_OK:
        return {
            "ok": False,
            "reason": "AIS simulation not loaded.",
            "frames": [],
            "center": AIS_SIMULATION_CENTER,
        }
    return {
        "ok": True,
        "frames": AIS_SIMULATION_FRAMES,
        "center": AIS_SIMULATION_CENTER,
    }

# -------------------------------------------------------------------------
# STREAMING FRAME-BY-FRAME ENDPOINT
# -------------------------------------------------------------------------
@app.get("/api/ais-sim")
def get_real_ais_frame():
    global CURRENT_AIS_FRAME

    if not AIS_LOADED_OK or not AIS_SIMULATION_FRAMES:
        return {"ok": False, "reason": "AIS not loaded", "points": []}

    frame = AIS_SIMULATION_FRAMES[CURRENT_AIS_FRAME]
    vessels = frame["vessels"]

    CURRENT_AIS_FRAME = (CURRENT_AIS_FRAME + 1) % len(AIS_SIMULATION_FRAMES)

    for v in vessels:
        v["timestamp"] = int(time.time())

    return {
        "ok": True,
        "count": len(vessels),
        "frame_index": CURRENT_AIS_FRAME,
        "points": vessels,
        "center": AIS_SIMULATION_CENTER,
    }
