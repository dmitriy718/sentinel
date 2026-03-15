# Settings: Notifications

## What are Notification Settings?
This is where you configure HOW you receive alerts — via email, Telegram, SMS, or WhatsApp. You enter your credentials here so Sentinel can send you real-time alerts when events are detected.

## What problem does it solve?
Without notifications, you'd have to watch the dashboard 24/7. Notifications push critical information to your phone or inbox so you can respond quickly, even when you're not at the computer.

## How to configure each channel

### Email (SMTP)
1. Go to Settings > Notifications > Email
2. Toggle "Enable" on
3. Enter your SMTP details:
   - **Recipient Email**: Where alerts go (e.g., your email)
   - **SMTP Host**: Your email provider's SMTP server (e.g., `smtp.gmail.com`)
   - **SMTP Port**: Usually 587 for TLS
   - **SMTP Username**: Your email address
   - **SMTP Password**: Your email password or app-specific password
4. Click "Send Test" to verify
5. Click "Save All Changes"

**Gmail users**: You need an App Password, not your regular password. Go to Google Account > Security > App passwords.

### Telegram
1. Create a bot: Message @BotFather on Telegram, send `/newbot`, follow prompts
2. Copy the bot token
3. Get your chat ID: Message @userinfobot on Telegram
4. Enter both in Settings > Notifications > Telegram
5. Toggle "Enable" on, test, and save

### SMS (Twilio)
1. Create a Twilio account at twilio.com
2. Get your Account SID and Auth Token from the Twilio Console
3. Buy a phone number on Twilio
4. Enter all details in Settings > Notifications > SMS
5. Toggle "Enable" on, test, and save

### WhatsApp (Twilio)
Same as SMS but uses Twilio's WhatsApp API. You'll need to set up a WhatsApp sender in the Twilio Console.

## Tradeoffs
- **Email**: Free but may be delayed. Best for detailed alerts with thumbnails.
- **Telegram**: Free, instant, includes photos and video clips. Recommended.
- **SMS**: Costs money per message via Twilio. Rate-limited to 1 per alert type per 5 minutes. Best for critical-only alerts.
- **WhatsApp**: Costs money via Twilio. Good if your team already uses WhatsApp.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Test email fails | Double-check SMTP credentials. For Gmail, make sure you're using an App Password. Check that your firewall allows outbound port 587. |
| Telegram test fails | Verify bot token is correct. Make sure you've messaged the bot at least once (Telegram bots can't initiate conversations). |
| SMS test fails | Check Twilio account balance. Verify Account SID and Auth Token are from the Twilio Console dashboard. |
| Getting too many notifications | Adjust which notifications you receive in the Notification Preferences tab. You can silence low-severity alerts. |
| Not getting any notifications | Make sure the channel is enabled (green "Active" badge). Check that your notification preferences aren't set to silence everything. |
