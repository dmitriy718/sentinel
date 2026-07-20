# Password and Session Security

Use a unique password with at least 12 characters, an uppercase letter, a
number, a symbol, no whitespace, and no more than 72 UTF-8 bytes. A password
manager is recommended.

## Change a password

Open **Settings > Security**, enter the current password and a compliant new
password, then submit. A successful change revokes existing sessions; sign in
again with the new password.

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
