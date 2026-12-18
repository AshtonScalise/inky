# Security policy (summary)

- **Device certificates**: each Tidehub has its own certificate, valid for 397 days. Lantern starts warning 30 days
  before expiry. An expired certificate causes RN-305.
- **API keys**: Lantern API keys expire after 90 days and cannot be renewed, only replaced. Keys are scoped per
  site; a key for one aquarium can never read another aquarium's data.
- **Access reviews**: team leads review who can access production every quarter, in the first week of January,
  April, July and October.
- **Customer data**: readings belong to the customer. Marrowfield may use them in aggregate only, never per site,
  and deletes a customer's raw readings within 30 days of a contract ending.
- **Reporting**: suspected security issues go to the #security-response channel, never to a public ticket.
