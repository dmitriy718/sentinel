# Settings: Account Information

## What is the Account tab?
The Account tab in Settings displays your business and subscription information. All fields on this page are **read-only** and cannot be changed through the dashboard. This is by design.

## What problem does it solve?
You need to see your account details (business name, subscription tier, storage quota, email, and role) at a glance. Making these fields read-only prevents accidental changes to critical subscription data and ensures billing and licensing stay consistent.

## What you'll see

### Protected Information
A highlighted notice at the top explains that these fields are managed by Horizon Services:

| Field | Example | Why it's read-only |
|-------|---------|-------------------|
| **Business Name** | "Acme Hardware" | Tied to your license and legal agreement. |
| **Subscription Tier** | "Basic", "Pro", "Enterprise" | Determines feature access, camera limits, and storage quota. |
| **Storage Quota** | "100 GB" | Allocated based on subscription tier and hardware. |
| **User Email** | "admin@acme.com" | The login credential linked to your account. |
| **User Role** | "Owner", "Admin", "Viewer" | Controls what you can change in the system. Viewers have read-only access to all settings. |

Each field is shown with a lock icon to make the read-only status clear.

### Need Changes?
Below the account fields, a "Need Changes?" card provides contact information for Horizon Services:

- **Email**: support@horizonsvc.com
- **Phone**: 1-800-HORIZON

Contact them to update your subscription, business name, system location, user email, user role, or add-ons.

### About
At the bottom of the Account tab, the system version and hardware information are displayed:
- Product name and the currently running API version
- A summary detected from the current host, including CPU, GPU, and memory
  where available (for example, an Intel Core Ultra processor with an NVIDIA
  RTX laptop GPU, or an NVIDIA Jetson model)
- Product description ("Edge AI Surveillance & Business Analytics")

The values are read from the machine rather than hard-coded for a Jetson.
Include this information when contacting support so they can assist you more
quickly.

## Tradeoffs
- The trade-off for read-only fields is that you cannot make quick changes yourself. This is intentional: subscription and identity fields require verification to prevent unauthorized modifications.
- If you need urgent changes (e.g., locking out a former employee's email), call the support phone number rather than emailing for faster turnaround.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Account tab shows "Loading account information..." indefinitely | The backend may be unreachable. Refresh the page. If it persists, the API service may need a restart — contact Horizon Services. |
| About shows "Detecting system hardware..." | The hardware-information request did not complete. Refresh the page and verify the Sentinel API is running. |
| Business name or email is wrong | Contact Horizon Services at support@horizonsvc.com or 1-800-HORIZON to correct it. |
| Role shows "Viewer" but I should be an admin | Your account was provisioned with viewer-level access. Ask the account owner to contact Horizon Services to upgrade your role. |
| "Unknown" appears for the business name | The tenant record may not be fully set up. Contact Horizon Services with your system serial number and login email. |
| I want to change my subscription tier | Contact Horizon Services. They will update your tier and adjust storage quota and feature access accordingly. |
