# Sensor calibration guide

Tidehub probes drift over time. Lantern compares each probe against the weekly manual test that aquarists log.

## When to recalibrate

| Probe | Recalibrate when the drift exceeds | Routine interval |
|---|---|---|
| pH | 0.15 pH units | every 30 days |
| Temperature | 0.4 °C | every 180 days |
| Salinity | 0.8 PSU | every 60 days |
| Dissolved oxygen | 0.5 mg/L | every 14 days |

Dissolved oxygen probes drift fastest, which is why their interval is the shortest.

## Two-point pH calibration

1. Rinse the probe in distilled water.
2. Place it in the pH 7.00 buffer and wait for a stable reading (Lantern shows a green "stable" dot after 45 seconds
   without change).
3. Press **Calibrate > Point 1** in Lantern.
4. Rinse again, place it in the pH 10.00 buffer, wait for "stable", press **Point 2**.
5. Lantern rejects the calibration if the slope is outside 92-102%; the probe is then worn out and must be replaced.

Never calibrate during the 06:00-07:00 feeding hour: feeding changes the water chemistry and skews the reading.
