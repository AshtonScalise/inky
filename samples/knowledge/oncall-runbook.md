# On-call runbook

## Severity levels

| Severity | Meaning | Acknowledge within | Status updates |
|---|---|---|---|
| SEV1 | Animals at risk: a tank has no monitoring, or a critical reading (e.g. oxygen) is unreported | 5 minutes | every 15 minutes |
| SEV2 | Monitoring degraded for more than one site, or alerts delayed by over 10 minutes | 15 minutes | every 30 minutes |
| SEV3 | One site degraded, a workaround exists | 2 hours | daily |
| SEV4 | Cosmetic or documentation issue | next business day | none |

A SEV1 always pages both the primary and the secondary on-call at once. Any engineer may declare a SEV1; only the
incident commander may downgrade it.

## Rotation

The on-call week starts **Wednesday at 10:00 local time** (not Monday, so hand-overs never land on a release day).
Primary and secondary swap mid-rotation on Saturday at 10:00. Hand-over notes go in the #reliability channel.

## First steps for any page

1. Acknowledge in Beacon so the page stops escalating.
2. Open the Lantern "Site health" board and check whether the affected Tidehubs are still sending heartbeats.
3. If heartbeats stopped for a whole site, it is almost always the site's network: call the site contact listed in
   Lantern before touching any service.
4. If heartbeats arrive but readings are missing, check Currentline's ingest lag graph (normal is under 20 seconds).

## Escalation

If the primary has not acknowledged within the time for the severity, Beacon pages the secondary; after twice that
time it pages the Reliability team lead.
