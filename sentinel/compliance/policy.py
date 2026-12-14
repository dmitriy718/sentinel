"""Versioned biometric policy that an owner acknowledges during face onboarding.

The compliance gate stays closed until the tenant's acknowledged hash equals
:func:`current_policy_hash`. Changing the policy text changes the hash, which
re-closes the gate until an owner re-acknowledges it.
"""

from __future__ import annotations

import hashlib

BIOMETRIC_POLICY_VERSION = "2026-12-14"

BIOMETRIC_POLICY_TEXT = """\
Sentinel face recognition — operator acknowledgement (version 2026-12-14)

1. Purpose. Face recognition is used only for site security: recognising enrolled
   people at entrances and flagging enrolled watchlist subjects for human review.
   It is never used for employee productivity or behaviour scoring.
2. Notice. Visible notice is posted where face recognition operates, plus any
   additional notices the site's jurisdiction requires (shown in Sentinel).
3. Lawful basis. Every enrolled person has a recorded basis (consent, employment,
   or an incident record where the jurisdiction allows it). Minors require verified
   parental consent.
4. Human review. A match is a "possible match" until a person verifies it. No
   automated adverse action is taken on a match.
5. Retention. Face templates are encrypted on this device, never leave it, and are
   deleted on withdrawal, erasure, or expiry. Match logs follow the configured
   retention.
6. Rights. People can request access to, or erasure of, their data; requests are
   answered within the legal deadline.
"""


def current_policy_hash() -> str:
    return hashlib.sha256(BIOMETRIC_POLICY_TEXT.encode("utf-8")).hexdigest()
