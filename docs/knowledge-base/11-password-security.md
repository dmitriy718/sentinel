# Password and Session Security

Use a unique password with at least 12 characters, an uppercase letter, a
lowercase letter, a number, a supported symbol, no whitespace, and no more
than 72 UTF-8 bytes. A password manager is recommended. A replacement cannot
reuse the current password.

## First login with an assigned password

Bootstrap and administrator-created accounts begin with
`password_change_required`. After the assigned password is accepted, Sentinel
opens the dedicated replacement screen instead of the dashboard. This is not
only a browser redirect: operational API dependencies return a protected
`password_change_required` response until activation is complete.

The restricted session can read its own identity, validate a proposed
password, submit the replacement, or sign out. It cannot view cameras, alerts,
analytics, settings, media, or administrative data.

```text
assigned password -> restricted login -> private replacement
                                      -> revoke every session
                                      -> sign in with new password
```

On success Sentinel clears the required marker, advances the user's token
version, revokes all refresh sessions, removes authentication cookies, and
requires a fresh login. Do not share the assigned password through ordinary
email or reuse it for a camera, provider, or other account.

## Change a password

Open **Settings > Security**, enter the current password and a compliant new
password, then submit. A successful change revokes existing sessions; sign in
again with the new password. Settings also treats any entered password field as
unsaved work: another subsection cannot be opened until the password is changed
or **Discard changes** is selected.

## Login protection

Sentinel limits repeated login attempts and returns a generic authentication
failure so account existence is not disclosed. If throttled, stop retrying and
wait for the displayed/recommended interval.

## Lost access

Use the approved recovery process and verified support contact for the
installation. New-site provisioning is idempotent and deliberately does not
overwrite an existing password. Support staff must not send a password through
email, place it in command arguments, or rewrite a database hash from a copied
snippet.

If compromise is suspected, isolate public exposure, revoke/reset through the
approved process, rotate related secrets where necessary, and review the audit
trail.
