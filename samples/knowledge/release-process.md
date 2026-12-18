# Release process

Reefnet ships on a **weekly release train every Tuesday at 14:00 UTC**.

## Timeline

- **Friday 18:00 UTC**: code freeze for the coming Tuesday's train. After the freeze only fixes labelled
  `train-blocker` are merged.
- **Monday**: release candidate deployed to the staging site "Kelp Room" (a real 2,000-litre test tank).
- **Tuesday 14:00 UTC**: production rollout, 10% of sites first, the rest after 2 hours if no SEV1 or SEV2 opened.

## Approvals

A release needs approval from the release captain of the week and, if it changes Tidehub firmware, from Hardware
Systems as well. Firmware releases go out to at most 25% of hubs per day.

## Rolling back

Any on-call engineer may roll back without asking. Run `reefctl rollback --train <date>` and post in
#reliability. Firmware cannot be rolled back remotely below version 4.2; those hubs need a site visit.

## No-release weeks

There is no train in the last two weeks of December or during the annual "Spawning Season" window (15-30 April),
when the aquariums are busiest.
