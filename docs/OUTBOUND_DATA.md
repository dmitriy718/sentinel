# Outbound Data and Support Artifacts

Sentinel is local-first, but configured integrations may transmit data. The
authenticated outbound map lists enabled categories and destination hostnames
without secrets.

## Outbound categories

| Category | Potential data | Media |
|---|---|---|
| Webhook | Event type, alert/camera/zone IDs, severity, confidence | No |
| Email | Formatted alert and configured recipient | Optional thumbnail/clip |
| Slack/Telegram/SMS/WhatsApp | Formatted alert and provider destination | Provider-dependent |
| Remote heartbeat | Device/version/license summary and allow-listed health values | No |

Every destination is configuration-controlled. Webhooks and remote heartbeat
require HTTPS public destinations, reject redirects, ignore ambient proxy
configuration, use tight timeouts, and sanitize failures.

## Support bundle allow-list

The one-click ZIP contains:

- readiness results;
- continuity counts;
- outbound categories/hosts;
- hardware and architecture;
- environment, model name, precision, input size, resource mode, and retention
  duration.

It does not contain logs, arbitrary configuration, URLs with credentials,
provider tokens, JWTs, secret files, database content, frames, clips, face
data, plate data, or evidence. Operators should still review the archive before
sending it outside the customer site.

## Privacy export

The tenant privacy export includes operational record inventories needed for
access requests and portability while replacing password hashes, encrypted
camera sources, webhook secrets, and equivalent credential fields with
redaction markers. Large record sets are streamed rather than assembled as one
in-memory document.
