# Notification Preferences

## What are Notification Preferences?
Notification Preferences let you control exactly which types of notifications you receive and through which channels. Instead of getting every alert on every channel, you can fine-tune what matters to you: security alerts by severity level, system events, camera status changes, and account activity.

## What problem does it solve?
Without granular preferences, you either get flooded with every detection on every channel (notification fatigue) or miss critical events because you turned off a channel entirely. Preferences let you stay informed about what matters without the noise.

## How notifications are routed by severity

Sentinel uses severity-based routing to determine when and how notifications are sent:

| Severity | Routing behavior |
|----------|-----------------|
| **Critical** | Sent immediately to ALL enabled channels. Never suppressed. |
| **High** | Sent immediately to all enabled channels. |
| **Medium** | Delayed by 30 seconds before dispatch (to allow for deduplication of rapid-fire events). |
| **Low / Info** | Not sent as real-time notifications. These are visible only on the Alerts page and in the Alert Summary chart on Analytics. |

### SMS rate limiting
SMS notifications (via Twilio) are rate-limited to 1 message per alert type per 5 minutes per user. This prevents runaway charges during event bursts. Other channels (email, Telegram, WhatsApp) are not rate-limited beyond the severity-based routing above.

## Which notifications can be toggled

Users can choose to receive notifications for the following categories:

| Category | What it covers |
|----------|---------------|
| **Security alerts (Critical)** | Weapon detection, active intrusion, zone breach with high confidence |
| **Security alerts (High)** | Restricted zone entry, unrecognized person in secure area |
| **Security alerts (Medium)** | Person or vehicle detected in monitored zone, unusual activity |
| **System events** | Pipeline restart, safe mode activation, disk space warnings, service errors |
| **Camera status** | Camera goes offline, camera comes back online |
| **Account changes** | Settings modifications trigger audit trail emails to both the customer contact and support@horizonsvc.com |

### Audit trail notifications
Any change to dashboard settings automatically generates an SMTP email to the customer's registered contact address and to Horizon Services (support@horizonsvc.com). These cannot be disabled — they are part of the security audit trail.

## How to configure

### Per-channel setup
Each notification channel (Email, Telegram, SMS, WhatsApp) is configured independently in Settings > Notifications:

1. Expand the channel card by clicking on it.
2. Toggle **Enable** on or off.
3. Fill in the required credentials (see the [Notification Settings guide](08-settings-notifications.md) for per-channel instructions).
4. Click **Send Test** to verify the channel works.
5. Click **Save All Changes** at the top.

### Adjusting what you receive
To reduce noise without disabling a channel entirely:
- **Raise the confidence threshold** in Settings > System — this reduces the number of alerts generated in the first place.
- **Use severity filters** — Low and Info severity events are never pushed as notifications, only logged.
- **Disable specific channels for non-critical alerts** — For example, keep Telegram active for all alerts but only enable SMS for critical severity.

## Tradeoffs
- Disabling notifications for medium-severity events means you will only learn about them by checking the dashboard. If you are not checking regularly, consider keeping at least one channel active for medium alerts.
- SMS costs money per message. If cost is a concern, reserve SMS for critical-only alerts and use Telegram (free) for everything else.
- Audit trail emails cannot be turned off. If you find them excessive, set up an email filter to route them to a dedicated folder.
- The 30-second delay on medium-severity notifications means you will not be alerted instantly. This is by design to prevent alert storms during busy periods.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Getting too many notifications | Raise the confidence threshold in Settings > System to reduce alert volume. Also check that "Detect All Objects" is not enabled unless you need it. |
| Not getting critical alert notifications | Verify the channel is enabled (green "Active" badge) and credentials are correct. Click "Send Test" to confirm delivery. Check spam/junk folders for email. |
| SMS notifications stopped but Telegram still works | Check your Twilio account balance. SMS requires a funded Twilio account. Also check the rate limit — you may be hitting the 1-per-5-minutes cap. |
| I keep getting emails about settings changes I made myself | These are audit trail notifications and cannot be disabled. They ensure a record of all configuration changes for security purposes. |
| Medium-severity alerts arrive late | This is expected. Medium alerts are delayed by 30 seconds to allow for deduplication. If you need them instantly, contact Horizon Services about adjusting the dispatch delay. |
| Notifications work for one channel but not another | Each channel is independent. Check that the non-working channel is enabled, has valid credentials, and passes the "Send Test" check. |
