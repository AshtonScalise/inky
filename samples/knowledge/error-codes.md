# Tidehub and Currentline error codes

Codes start with `RN-`. The first digit says where the error comes from: 1 = Tidehub hardware, 2 = Tidehub
firmware, 3 = Currentline ingestion, 4 = Shoal storage.

| Code | Meaning | What to do |
|---|---|---|
| RN-104 | pH probe not detected | Reseat the probe cable; if it persists, replace the probe (part MA-PH-7). |
| RN-117 | Temperature probe reading out of physical range (below -5 °C or above 60 °C) | Probe is faulty; replace it. Never trust readings from that probe until replaced. |
| RN-201 | Firmware watchdog reset | Usually harmless once. Three or more in 24 hours: open a SEV3 for Hardware Systems. |
| RN-214 | Reading buffer over 80% full (the hub has been offline a long time) | Restore the hub's network within the 72-hour buffer window or readings will be lost oldest-first. |
| RN-233 | Clock drift over 2 seconds | The hub could not reach the time server; readings are still stored but flagged. Check outbound NTP (UDP 123). |
| RN-305 | Batch rejected: bad signature | The hub's device certificate expired or was revoked. Re-provision the hub from Lantern > Devices. |
| RN-342 | Ingest lag over 60 seconds | Currentline is behind. This is a SEV2 if it lasts more than 10 minutes. |
| RN-410 | Shoal write throttled | Storage is near its write quota; Data Platform must raise it. Readings are retried for 1 hour. |
