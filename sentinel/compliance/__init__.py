"""Compliance rules for biometric features (face recognition).

``jurisdictions`` holds the versioned, data-driven jurisdiction rules table and the
resolver that combines country, state, city, and site-type overlays into one set of
effective rules. ``gate`` evaluates whether a camera's face-capture gate is open.

The gate is enforced upstream (design v3 §A): inference produces no head crops for a
camera whose gate is not open, and the faces service and worker re-check it. The rules
table is a legal-signoff release gate; rows marked "verify with counsel" must be
cleared by the product owner before release.
"""
