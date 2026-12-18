# Reefnet platform overview

Marrowfield Aquatics (fictional) runs **Reefnet**, a platform that monitors water quality in public aquariums and
fish farms.

## Components

- **Tidehub**: the sensor hub installed at each tank. It reads pH, temperature, salinity and dissolved oxygen every
  15 seconds and buffers up to 72 hours of readings if the network is down.
- **Currentline**: the ingestion service. Tidehubs send batches to Currentline over MQTT on port 8883 (TLS only).
- **Shoal**: the time-series database. Raw readings are kept for 400 days, hourly averages forever.
- **Lantern**: the web dashboard that aquarists use. Alerts appear in Lantern and are paged out through Beacon.
- **Beacon**: the alerting service. It evaluates alert rules every 30 seconds.

## Ownership

| Component | Owning team | Team channel |
|---|---|---|
| Tidehub firmware | Hardware Systems | #hw-tidehub |
| Currentline, Shoal | Data Platform | #data-platform |
| Lantern | Customer Apps | #lantern |
| Beacon | Reliability | #reliability |

The platform architect is Priya Okonkwo-Lindqvist; the Reliability team lead is Mateo Brandvold.
