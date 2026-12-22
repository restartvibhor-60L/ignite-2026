import os
import json
from datetime import datetime, timezone
from typing import Optional
import requests
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(title="AgriSense API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def fetch_weather(lat: Optional[float], lon: Optional[float], location_name: str):
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if lat is None or lon is None:
        return {
            "location": location_name,
            "temperature_c": None,
            "humidity_pct": None,
            "rain_mm": None,
            "wind_kmh": None,
            "spray_status": "UNKNOWN",
            "spray_message": "Provide GPS coordinates to get live weather and spray-window advice.",
            "source": "Missing GPS coordinates",
            "updated_at": now_iso,
            "data_status": "missing",
        }
    try:
        url = (
            f"https://api.open-meteo.com/v1/forecast?"
            f"latitude={lat}&longitude={lon}"
            f"&current=temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m"
        )
        res = requests.get(url, timeout=5).json()
        cur = res.get("current", {})
        rain = cur.get("precipitation", 0.0) or 0.0
        wind = cur.get("wind_speed_10m", 0.0) or 0.0

        if rain > 0.5:
            spray_status = "WAIT"
            spray_msg = "Rain detected — avoid spraying now so inputs do not wash off. Check field drainage."
        elif wind > 18.0:
            spray_status = "CAUTION"
            spray_msg = "High wind speed — spraying may drift. Wait for calmer conditions."
        else:
            spray_status = "SAFE"
            spray_msg = "Low rain and calm wind — generally suitable window for scheduled field care."

        return {
            "location": location_name,
            "temperature_c": cur.get("temperature_2m"),
            "humidity_pct": cur.get("relative_humidity_2m"),
            "rain_mm": rain,
            "wind_kmh": wind,
            "spray_status": spray_status,
            "spray_message": spray_msg,
            "source": "Open-Meteo Live Weather API",
            "updated_at": now_iso,
            "data_status": "verified",
        }
    except Exception:
        return {
            "location": location_name,
            "temperature_c": None,
            "humidity_pct": None,
            "rain_mm": None,
            "wind_kmh": None,
            "spray_status": "UNKNOWN",
            "spray_message": "Live weather unreachable right now. Follow your local official weather advisory.",
            "source": "Offline fallback (no live data)",
            "updated_at": now_iso,
            "data_status": "missing",
        }


@app.get("/")
def health():
    return {
        "status": "ok",
        "app": "AgriSense",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }


@app.post("/analyze-soil")
async def analyze_soil(
    location_name: str = Form("Unspecified location"),
    season: str = Form("Current season"),
    acres: float = Form(1.0),
    water_source: str = Form("Unknown"),
    soil_clues: str = Form(""),
    language: str = Form("en"),
    lat: Optional[float] = Form(None),
    lon: Optional[float] = Form(None),
    soil_image: Optional[UploadFile] = File(None),
):
    weather = fetch_weather(lat, lon, location_name)
    api_key = os.getenv("GEMINI_API_KEY")

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    has_image = soil_image is not None and (soil_image.filename or "") != ""

    fallback_analysis = {
        "estimated_soil_profile": "Surface texture cannot be verified without a clear photo or lab test",
        "visible_clues_only": soil_clues or "No visual clues provided yet.",
        "confidence_label": "Estimated — confirm with a Soil Health Card / local lab test",
        "recommended_crops": [
            {
                "name": "Millets / Drought-tolerant pulses (general option)",
                "reason": "Lower water risk when local irrigation or soil lab data is not confirmed.",
            }
        ],
        "yield_outlook_range": f"Regional validation required before estimating yield for {acres} acre(s)",
        "input_and_nutrient_guidance": (
            "Do not apply exact chemical dosages without a verified soil test / Soil Health Card. "
            "Focus on organic matter preparation and consult a local agriculture officer for dosage."
        ),
        "farming_coach_steps": [
            {"stage": "Prepare", "action": "Take a clear soil photo in daylight or collect a sample for a soil test."},
            {"stage": "Grow", "action": f"Match watering to crop stage and available source ({water_source})."},
            {"stage": "Protect", "action": weather["spray_message"]},
            {"stage": "Harvest", "action": "Monitor moisture and compare nearby market rates before selling."},
        ],
        "data_quality": {
            "known": ["Location label", "Season", "Land area (acres)", "Water source"],
            "estimated": ["Surface soil profile"],
            "missing": ["Verified lab pH/NPK", "Previous crop history"] + ([] if lat and lon else ["Live GPS weather"]),
        },
        "source_note": "AgriSense rule fallback (AI unavailable or offline)",
        "updated_at": now_iso,
    }

    if api_key:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            prompt = f"""
You are AgriSense, a careful, voice-friendly farming advisor.
Analyze the farmer's input and attached soil photo (if present).

Context:
- Location: {location_name}
- Season: {season}
- Land size: {acres} acre(s)
- Water source: {water_source}
- Extra farmer clues: {soil_clues or "None"}
- Live Weather ({weather['source']}): Temp {weather['temperature_c']}C, Humidity {weather['humidity_pct']}%, Rain {weather['rain_mm']}mm, Wind {weather['wind_kmh']}km/h
- Output language: {language}

Strict trust rules:
1. Treat any soil photo strictly as an ESTIMATED surface profile. NEVER invent pH, NPK, or exact chemical fertilizer dosages from a photo.
2. Recommend a Soil Health Card / lab test for exact pH, nutrients, and chemical dosages.
3. Express any yield outlook strictly as a realistic range for {acres} acre(s), never a single guaranteed number.
4. Keep advice clear, practical, and easy to read aloud.

Return ONLY valid JSON (no markdown fences) matching this exact structure:
{{
  "estimated_soil_profile": "Surface soil guess from photo/clues only",
  "visible_clues_only": "Color, texture, cracking, or moisture clues seen (or ask for a clearer photo)",
  "confidence_label": "Estimated — confirm with a Soil Health Card / local lab test",
  "recommended_crops": [
    {{"name": "Crop option 1", "reason": "Why it fits location, water, and season"}},
    {{"name": "Crop option 2", "reason": "Backup option and reason"}}
  ],
  "yield_outlook_range": "Realistic harvest range for {acres} acre(s) (labeled as estimate)",
  "input_and_nutrient_guidance": "Safe soil prep / organic & nutrient timing note; explicitly state no exact chemical dose without a soil test",
  "farming_coach_steps": [
    {{"stage": "Prepare", "action": "..."}},
    {{"stage": "Grow", "action": "..."}},
    {{"stage": "Protect", "action": "..."}},
    {{"stage": "Harvest", "action": "..."}}
  ],
  "data_quality": {{
    "known": ["..."],
    "estimated": ["..."],
    "missing": ["..."]
  }}
}}
"""
            contents = [prompt]
            if has_image:
                img_bytes = await soil_image.read()
                if img_bytes:
                    mime = soil_image.content_type or "image/jpeg"
                    contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

            res = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=contents,
            )
            raw = res.text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            parsed = json.loads(raw)
            parsed["source_note"] = "Gemini 2.5 Flash (estimated guidance) + Open-Meteo"
            parsed["updated_at"] = now_iso
            return {"weather": weather, "analysis": parsed}
        except Exception as e:
            fallback_analysis["debug_error"] = str(e)

    return {"weather": weather, "analysis": fallback_analysis}
