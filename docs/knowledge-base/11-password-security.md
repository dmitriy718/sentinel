# Password & Security

## What is this about?
Sentinel enforces password requirements to protect your surveillance system from unauthorized access. This article covers the password policy, how to change your password, and security best practices for your Sentinel deployment.

## What problem does it solve?
A weak password on a surveillance system is a serious risk — it could give an attacker access to live camera feeds, stored video clips, and the ability to disable alerts. Strong password requirements and security practices keep your system protected.

## Password requirements
When setting or changing your password, all of the following must be met:

| Requirement | Rule |
|-------------|------|
| **Length** | 12 or more characters |
| **Uppercase** | At least 1 uppercase letter (A-Z) |
| **Number** | At least 1 digit (0-9) |
| **Symbol** | At least 1 special character (e.g., !, @, #, $, %, &) |

The password change form shows a live checklist with red and green indicators as you type, so you can see which requirements are met before submitting.

## Changing your password
1. Go to **Settings** > **Account** tab.
2. Use the password change section to enter your current password and your new password.
3. The requirement checklist updates in real time as you type the new password:
   - Green check = requirement met
   - Red X = requirement not yet met
4. Once all four requirements are met, click **Change Password**.
5. You will be asked to log in again with your new password.

## Security best practices

### For your password
- Do not reuse passwords from other services.
- Use a password manager to generate and store a strong, unique password.
- Never share your Sentinel login credentials over email or messaging apps.
- Change your password immediately if you suspect it has been compromised.

### For your Sentinel system
- **Network access** — Sentinel runs on your local network by default. Do not expose port 8443 to the public internet without a VPN or firewall.
- **HTTPS** — The system uses a self-signed TLS certificate. For production deployments, your installer can replace it with a proper certificate.
- **Login rate limiting** — Sentinel blocks login attempts after 5 failures from the same IP address within 60 seconds. This protects against brute-force attacks.
- **JWT tokens** — Authentication uses short-lived access tokens with refresh tokens. Tokens are derived from device-specific keys, so they cannot be used on a different Sentinel unit.
- **Credential storage** — Passwords are hashed with bcrypt (12 rounds). Notification channel secrets (SMTP passwords, API tokens) are stored encrypted and displayed masked in the UI.

### If you're locked out
If you forget your password or get locked out after too many attempts:
1. Wait 60 seconds for the rate limit to reset, then try again.
2. If you've forgotten your password entirely, contact Horizon Services to reset it.
   - **Email**: support@horizonsvc.com
   - **Phone**: 1-800-HORIZON

## Tradeoffs
- The 12-character minimum is stricter than many consumer services, but appropriate for a system with access to live surveillance feeds.
- Rate limiting (5 attempts per 60 seconds) can be inconvenient if you are trying to remember your password, but it is essential to prevent brute-force attacks.
- Password changes require re-authentication. This is a security feature, not a bug.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| "Too many login attempts" error | Wait 60 seconds and try again. The rate limit resets automatically. |
| Password change form does not accept my password | Check the live requirement checklist. All four indicators must be green (12+ characters, 1 uppercase, 1 number, 1 symbol). |
| I forgot my password | Contact Horizon Services at support@horizonsvc.com or 1-800-HORIZON to request a password reset. |
| I changed my password but the old one still works | Clear your browser cache and cookies, then log out and back in. Cached tokens may still be valid until they expire. |
| Someone else may know my password | Change it immediately in Settings > Account. If you cannot access the system, contact Horizon Services to reset it and revoke active sessions. |
