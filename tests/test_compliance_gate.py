"""Tests for the jurisdiction rules table and the per-camera face-capture gate."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from sentinel.compliance import jurisdictions as J
from sentinel.compliance.gate import (
    R_AWAITING_CONFIRMATION,
    R_CAMERA_DISABLED,
    R_CONSENTED_TIER_AUDIENCE,
    R_INVALID_AUDIENCE,
    R_JURISDICTION_DISABLED,
    R_JURISDICTION_INCOMPLETE,
    R_JURISDICTION_UNSUPPORTED,
    R_KILL_SWITCH,
    R_MISSING_ATTESTATIONS,
    R_ONBOARDING_NOT_STARTED,
    R_OPEN,
    R_POLICY_CHANGED,
    R_POLICY_NOT_ACKNOWLEDGED,
    R_PUBLIC_FACING_BLOCKED,
    R_RESIDENTIAL_PRIVATE,
    CameraGateInput,
    evaluate_camera_gate,
)

ALL_ATTESTATIONS = frozenset(
    {
        J.ATTEST_DPIA,
        J.ATTEST_APPROPRIATE_POLICY,
        J.ATTEST_MHMDA,
        J.ATTEST_SUBSTANTIAL_PUBLIC_INTEREST,
        J.ATTEST_SECURITY_PURPOSE_ONLY,
        J.ATTEST_COMPREHENSIVE_OPT_IN,
    }
)


def gate_input(**overrides) -> CameraGateInput:
    base = {
        "face_recognition_enabled": True,
        "faces_enabled": True,
        "onboarding_state": "active",
        "acknowledged_policy_hash": "h1",
        "current_policy_hash": "h1",
        "country": "US",
        "region": "GA",
        "city": "Atlanta",
        "site_type": "retail",
        "audience": "public_facing",
        "attestations": frozenset(),
    }
    base.update(overrides)
    return CameraGateInput(**base)


# --------------------------------------------------------------------------- table


def test_rules_version():
    assert J.RULES_VERSION == "2026-12-14"


@pytest.mark.parametrize("rule", J.RULES, ids=lambda r: r.key)
def test_every_rule_has_citation_and_effective_date(rule):
    assert len(rule.citations) >= 1
    assert all(isinstance(c, str) and c.strip() for c in rule.citations)
    assert isinstance(rule.effective_date, date)
    assert rule.tier in J.TIERS
    assert rule.display_name and rule.short_cite
    assert set(rule.allowed_bases) == set(J.LABEL_CATEGORIES)


def test_rule_keys_unique_and_expected():
    keys = [r.key for r in J.RULES]
    assert len(keys) == len(set(keys))
    for k in (
        "US",
        "US-IL",
        "US-TX",
        "US-WA",
        "US-CO",
        "US-MD",
        "US-MD-BALTIMORE",
        "US-NY",
        "US-NY-NYC",
        "US-NY-K12",
        "US-OR-PORTLAND",
        "US-CA",
        "US-COMPREHENSIVE",
        "GB",
        "EU",
    ):
        assert k in J.RULES_BY_KEY


def test_invalid_rule_rejected():
    with pytest.raises(ValueError):
        replace(J.RULES_BY_KEY["US"], tier="bogus")
    with pytest.raises(ValueError):
        replace(J.RULES_BY_KEY["US"], allowed_bases=J._bases(employee={"telepathy"}))
    with pytest.raises(ValueError):
        J._bases(staff={"consent"})


def test_baltimore_is_monitor_only():
    assert J.RULES_BY_KEY["US-MD-BALTIMORE"].monitor_only
    assert J.RULES_BY_KEY["US-MD-BALTIMORE"].needs_counsel_review


# --------------------------------------------------------------------------- resolve


@pytest.mark.parametrize(
    "country,region,city,site_type,tier,public_blocked,consent_only,disabled",
    [
        ("US", "GA", "Atlanta", "retail", J.TIER_DEFAULT_ON_ACK, False, False, False),
        ("US", "IL", "Chicago", "retail", J.TIER_BLOCKED_PUBLIC_1N, True, True, False),
        ("US", "TX", "Austin", "retail", J.TIER_CONSENTED_ONLY, False, True, False),
        ("US", "WA", "Seattle", "office", J.TIER_CONSENTED_ONLY, False, True, False),
        ("US", "CO", "Denver", "retail", J.TIER_CONSENTED_ONLY, False, True, False),
        ("US", "MD", "Annapolis", "retail", J.TIER_DEFAULT_ON_ACK, False, False, False),
        ("US", "MD", "Baltimore", "retail", J.TIER_DEFAULT_ON_ACK, False, False, False),
        ("US", "NY", "Albany", "retail", J.TIER_DEFAULT_ON_ACK, False, False, False),
        (
            "US",
            "NY",
            "New York City",
            "retail",
            J.TIER_DEFAULT_ON_ACK,
            False,
            False,
            False,
        ),
        ("US", "NY", "Buffalo", "k12_school", J.TIER_DISABLED_1N, True, True, True),
        (
            "US",
            "OR",
            "Portland",
            "retail",
            J.TIER_BLOCKED_PUBLIC_1N,
            True,
            False,
            False,
        ),
        ("US", "OR", "Salem", "retail", J.TIER_DEFAULT_ON_ACK, False, False, False),
        ("US", "ME", "Portland", "retail", J.TIER_DEFAULT_ON_ACK, False, False, False),
        (
            "US",
            "CA",
            "San Francisco",
            "retail",
            J.TIER_DEFAULT_ON_ACK,
            False,
            False,
            False,
        ),
        ("GB", None, "London", "retail", J.TIER_CONSENTED_ONLY, False, True, False),
        ("DE", None, "Berlin", "retail", J.TIER_DISABLED_1N, True, True, True),
    ],
)
def test_resolution_tiers(
    country, region, city, site_type, tier, public_blocked, consent_only, disabled
):
    r = J.resolve_rules(country, region, city, site_type)
    assert r.supported
    assert r.tier == tier
    assert r.public_facing_blocked is public_blocked
    assert r.consented_population_only is consent_only
    assert r.disabled is disabled


@pytest.mark.parametrize("cc", sorted(J.EEA_COUNTRIES))
def test_every_eea_country_disabled(cc):
    r = J.resolve_rules(cc, None, None, "retail")
    assert r.tier == J.TIER_DISABLED_1N
    assert r.rule_keys == ("EU",)
    assert r.max_log_retention_days == 30
    assert not r.unknown_logging_allowed
    assert all(not b for b in r.allowed_bases.values())


def test_switzerland_not_eea_and_unsupported():
    r = J.resolve_rules("CH", None, "Zurich", "retail")
    assert not r.supported and r.disabled


def test_overlay_keys_nyc_within_ny():
    r = J.resolve_rules("US", "NY", "Brooklyn", "retail")
    assert r.rule_keys == ("US", "US-NY", "US-NY-NYC")
    assert J.NOTICE_NYC_DCWP_SIGN in r.notice_requirements
    assert J.NOTICE_PUBLIC_BIOMETRIC_POLICY in r.notice_requirements  # union
    assert not r.unknown_logging_allowed
    upstate = J.resolve_rules("US", "NY", "Rochester", "retail")
    assert upstate.unknown_logging_allowed
    assert J.NOTICE_NYC_DCWP_SIGN not in upstate.notice_requirements


def test_overlay_portland_within_oregon_is_most_restrictive():
    r = J.resolve_rules("US", "OR", "Portland", "retail")
    assert r.rule_keys == ("US", "US-OR-PORTLAND", "US-COMPREHENSIVE")
    assert r.tier == J.TIER_BLOCKED_PUBLIC_1N
    assert r.sources["public_block"] == "US-OR-PORTLAND"
    # Oregon comprehensive-law attestation still unioned in.
    assert J.ATTEST_COMPREHENSIVE_OPT_IN in r.required_attestations


def test_baltimore_overlay_adds_no_restriction():
    md = J.resolve_rules("US", "MD", "Annapolis", "retail")
    balt = J.resolve_rules("US", "MD", "Baltimore", "retail")
    assert balt.monitor_keys == ("US-MD-BALTIMORE",)
    assert md.monitor_keys == ()
    assert balt.tier == md.tier
    assert balt.allowed_bases == md.allowed_bases
    assert balt.required_attestations == md.required_attestations


def test_normalization_of_names_and_aliases():
    assert J.resolve_rules("us", "Illinois", " chicago ", None).rule_keys == (
        "US",
        "US-IL",
    )
    assert J.resolve_rules("US", "US-IL", None, None).rule_keys == ("US", "US-IL")
    assert J.resolve_rules("UK", None, None, None).rule_keys == ("GB",)
    assert J.resolve_rules("US", "NY", "N.Y.C.", None).rule_keys[-1] == "US-NY-NYC"


def test_most_restrictive_intersection_of_bases():
    # NY K-12 (no bases) intersected with US-NY (all) -> nothing.
    r = J.resolve_rules("US", "NY", "New York", "k12_school")
    assert all(not b for b in r.allowed_bases.values())
    # Illinois: written release only, no incident.
    il = J.resolve_rules("US", "IL", "Chicago", "office")
    assert il.allowed_bases["employee"] == frozenset({J.BASIS_WRITTEN_RELEASE})
    assert il.allowed_bases["watchlist"] == frozenset()


def test_retention_takes_minimum():
    us = J.resolve_rules("US", "GA", None, None)
    assert us.default_log_retention_days == 30
    assert us.max_log_retention_days == 365
    assert us.default_watchlist_days == 90
    assert us.max_watchlist_days == 365
    gb = J.resolve_rules("GB", None, None, None)
    assert gb.max_log_retention_days == 30
    assert gb.default_log_retention_days == 30
    eu = J.resolve_rules("FR", None, None, None)
    assert eu.max_log_retention_days == 30
    # Incident disallowed -> watchlist cap collapses to zero.
    for st in ("IL", "TX", "CO"):
        assert J.resolve_rules("US", st, None, None).max_watchlist_days == 0
    # Statutory caps recorded on the rows even though product cap (365) is lower.
    assert J.RULES_BY_KEY["US-IL"].max_watchlist_days == 3 * 365
    assert J.RULES_BY_KEY["US-TX"].max_watchlist_days == 365
    assert J.RULES_BY_KEY["US-CO"].max_watchlist_days == 730


@pytest.mark.parametrize(
    "country,region,city,allowed",
    [
        ("US", "IL", None, False),
        ("US", "TX", None, False),
        ("US", "WA", None, False),
        ("US", "CO", None, False),
        ("GB", None, None, False),
        ("IT", None, None, False),
        ("US", "NY", "Queens", False),
        ("US", "GA", None, True),
        ("US", "CA", None, True),
        ("US", "NY", "Albany", True),
        ("US", "VA", None, True),
    ],
)
def test_unknown_logging_and_cap(country, region, city, allowed):
    r = J.resolve_rules(country, region, city, None)
    assert r.unknown_logging_allowed is allowed
    assert r.unknown_log_max_days == (7 if allowed else 0)
    assert J.clamp_unknown_log_days(r, 30) == (7 if allowed else 0)


def test_clamp_helpers():
    us = J.resolve_rules("US", "GA", None, None)
    assert J.clamp_log_retention(us, 9999) == 365
    assert J.clamp_log_retention(us, -3) == 0
    assert J.clamp_watchlist_days(us, 400) == 365
    gb = J.resolve_rules("GB", None, None, None)
    assert J.clamp_log_retention(gb, 90) == 30


@pytest.mark.parametrize(
    "country,region,attestations,expected",
    [
        ("US", "IL", (), False),
        ("US", "TX", (), False),
        ("US", "CO", (), False),
        ("US", "WA", (), False),
        ("US", "WA", (J.ATTEST_MHMDA,), True),
        ("GB", None, (J.ATTEST_DPIA, J.ATTEST_APPROPRIATE_POLICY), False),
        ("GB", None, (J.ATTEST_SUBSTANTIAL_PUBLIC_INTEREST,), True),
        ("US", "GA", (), True),
        ("US", "MD", (), True),
        ("DE", None, ALL_ATTESTATIONS, False),
    ],
)
def test_incident_basis_per_jurisdiction(country, region, attestations, expected):
    r = J.resolve_rules(country, region, None, None)
    assert (
        J.is_basis_allowed(r, "watchlist", J.BASIS_INCIDENT, attestations=attestations)
        is expected
    )


def test_basis_rules_for_non_watchlist_labels():
    us = J.resolve_rules("US", "GA", None, None)
    assert J.is_basis_allowed(us, "employee", J.BASIS_EMPLOYMENT)
    assert not J.is_basis_allowed(us, "visitor", J.BASIS_EMPLOYMENT)
    il = J.resolve_rules("US", "IL", None, None)
    assert not J.is_basis_allowed(il, "employee", J.BASIS_EMPLOYMENT)
    assert J.is_basis_allowed(il, "employee", J.BASIS_WRITTEN_RELEASE)
    with pytest.raises(ValueError):
        J.is_basis_allowed(us, "stranger", J.BASIS_CONSENT)


def test_minors_require_verified_parental_consent():
    us = J.resolve_rules("US", "GA", None, None)
    assert not J.is_basis_allowed(us, "visitor", J.BASIS_CONSENT, subject_is_minor=True)
    assert J.is_basis_allowed(
        us,
        "visitor",
        J.BASIS_CONSENT,
        subject_is_minor=True,
        parental_consent_verified=True,
    )
    # Incident and employment never serve as a minor's basis, even with parental consent.
    assert not J.is_basis_allowed(
        us,
        "watchlist",
        J.BASIS_INCIDENT,
        subject_is_minor=True,
        parental_consent_verified=True,
    )
    assert not J.is_basis_allowed(
        us,
        "employee",
        J.BASIS_EMPLOYMENT,
        subject_is_minor=True,
        parental_consent_verified=True,
    )
    req = J.minor_enrollment_requirements(us, "watchlist")
    assert (
        req["required_evidence"]
        == J.MINOR_REQUIRED_EVIDENCE
        == "verified_parental_consent"
    )
    assert req["allowed"] is False
    req = J.minor_enrollment_requirements(
        J.resolve_rules("US", "IL", None, None), "visitor"
    )
    assert req["allowed_bases"] == frozenset({J.BASIS_WRITTEN_RELEASE})
    with pytest.raises(ValueError):
        J.minor_enrollment_requirements(us, "nobody")


def test_ca_limit_spi_notice_and_co_wording():
    assert (
        J.NOTICE_CCPA_LIMIT_SPI
        in J.resolve_rules("US", "CA", None, None).notice_requirements
    )
    assert (
        J.NOTICE_CO_BIOMETRIC_POLICY
        in J.resolve_rules("US", "CO", None, None).notice_requirements
    )


def test_unknown_country_unsupported():
    r = J.resolve_rules("JP", None, "Tokyo", "retail")
    assert not r.supported
    assert r.tier == J.TIER_DISABLED_1N
    assert r.max_log_retention_days == 0


# --------------------------------------------------------------------------- gate


@pytest.mark.parametrize(
    "overrides,code",
    [
        ({"faces_enabled": False}, R_KILL_SWITCH),
        ({"face_recognition_enabled": False}, R_CAMERA_DISABLED),
        ({"onboarding_state": "not_started"}, R_ONBOARDING_NOT_STARTED),
        ({"onboarding_state": "bogus"}, R_ONBOARDING_NOT_STARTED),
        ({"onboarding_state": "awaiting_confirmation"}, R_AWAITING_CONFIRMATION),
        ({"acknowledged_policy_hash": None}, R_POLICY_NOT_ACKNOWLEDGED),
        ({"acknowledged_policy_hash": "old"}, R_POLICY_CHANGED),
        ({"country": None, "region": None, "city": None}, R_JURISDICTION_INCOMPLETE),
        ({"region": None}, R_JURISDICTION_INCOMPLETE),
        ({"country": "JP", "region": None}, R_JURISDICTION_UNSUPPORTED),
        ({"audience": "somewhere"}, R_INVALID_AUDIENCE),
        ({"audience": "residential_private"}, R_RESIDENTIAL_PRIVATE),
        # Kill switch outranks everything else.
        ({"faces_enabled": False, "country": "US", "region": "IL"}, R_KILL_SWITCH),
    ],
)
def test_gate_closed_states(overrides, code):
    d = evaluate_camera_gate(gate_input(**overrides))
    assert not d.open
    assert d.reason_code == code
    assert d.reason_text and "\n" not in d.reason_text
    assert d.unlock_hint
    assert not d.live_matching_allowed
    assert not d.watchlist_allowed
    assert not d.unknown_logging_allowed


def test_illinois_public_facing_closed_with_bipa_reason():
    d = evaluate_camera_gate(
        gate_input(region="IL", city="Chicago", attestations=ALL_ATTESTATIONS)
    )
    assert not d.open
    assert d.reason_code == R_PUBLIC_FACING_BLOCKED
    assert d.reason_text == "Blocked: Illinois public-facing camera — BIPA"
    assert "written release" in d.unlock_hint
    assert not d.live_matching_allowed


# (country, region, city, site_type, audience, attestations) -> (open, code, watchlist, unknown)
GATE_TABLE = [
    # default tier
    (
        ("US", "GA", "Atlanta", "retail", "public_facing", ()),
        (True, R_OPEN, True, True),
    ),
    (
        ("US", "GA", "Atlanta", "office", "employee_only", ()),
        (True, R_OPEN, True, True),
    ),
    (
        ("US", "GA", "Atlanta", "retail", "consented_population", ()),
        (True, R_OPEN, True, True),
    ),
    # Illinois
    (
        ("US", "IL", "Chicago", "office", "employee_only", ()),
        (False, R_CONSENTED_TIER_AUDIENCE, False, False),
    ),
    (
        ("US", "IL", "Chicago", "office", "consented_population", ()),
        (True, R_OPEN, False, False),
    ),
    # Texas / Colorado consented tier, no watchlist
    (
        ("US", "TX", "Austin", "retail", "public_facing", ()),
        (False, R_CONSENTED_TIER_AUDIENCE, False, False),
    ),
    (
        ("US", "TX", "Austin", "retail", "consented_population", ()),
        (True, R_OPEN, False, False),
    ),
    (
        ("US", "CO", "Denver", "office", "employee_only", ()),
        (False, R_CONSENTED_TIER_AUDIENCE, False, False),
    ),
    (
        ("US", "CO", "Denver", "office", "consented_population", ()),
        (True, R_OPEN, False, False),
    ),
    # Washington: MHMDA attestation required; incident allowed with it
    (
        ("US", "WA", "Seattle", "office", "consented_population", ()),
        (False, R_MISSING_ATTESTATIONS, False, False),
    ),
    (
        ("US", "WA", "Seattle", "office", "consented_population", (J.ATTEST_MHMDA,)),
        (True, R_OPEN, True, False),
    ),
    (
        ("US", "WA", "Seattle", "retail", "public_facing", (J.ATTEST_MHMDA,)),
        (False, R_CONSENTED_TIER_AUDIENCE, False, False),
    ),
    # UK: DPIA + APD; incident only with SPI condition
    (
        ("GB", None, "London", "retail", "consented_population", (J.ATTEST_DPIA,)),
        (False, R_MISSING_ATTESTATIONS, False, False),
    ),
    (
        (
            "GB",
            None,
            "London",
            "retail",
            "consented_population",
            (J.ATTEST_DPIA, J.ATTEST_APPROPRIATE_POLICY),
        ),
        (True, R_OPEN, False, False),
    ),
    (
        (
            "GB",
            None,
            "London",
            "retail",
            "consented_population",
            (
                J.ATTEST_DPIA,
                J.ATTEST_APPROPRIATE_POLICY,
                J.ATTEST_SUBSTANTIAL_PUBLIC_INTEREST,
            ),
        ),
        (True, R_OPEN, True, False),
    ),
    (
        (
            "GB",
            None,
            "London",
            "retail",
            "public_facing",
            (J.ATTEST_DPIA, J.ATTEST_APPROPRIATE_POLICY),
        ),
        (False, R_CONSENTED_TIER_AUDIENCE, False, False),
    ),
    # EU/EEA disabled for every audience
    (
        (
            "FR",
            None,
            "Paris",
            "retail",
            "consented_population",
            tuple(ALL_ATTESTATIONS),
        ),
        (False, R_JURISDICTION_DISABLED, False, False),
    ),
    (
        ("NO", None, "Oslo", "office", "employee_only", ()),
        (False, R_JURISDICTION_DISABLED, False, False),
    ),
    # NY K-12 disabled; NY office fine; NYC no unknown logging
    (
        ("US", "NY", "Buffalo", "k12_school", "consented_population", ()),
        (False, R_JURISDICTION_DISABLED, False, False),
    ),
    (
        ("US", "NY", "Buffalo", "office", "public_facing", ()),
        (True, R_OPEN, True, True),
    ),
    (
        ("US", "NY", "Manhattan", "retail", "public_facing", ()),
        (True, R_OPEN, True, False),
    ),
    # Portland OR: public-facing blocked; employee-only follows Oregon (attestation)
    (
        ("US", "OR", "Portland", "retail", "public_facing", tuple(ALL_ATTESTATIONS)),
        (False, R_PUBLIC_FACING_BLOCKED, False, False),
    ),
    (
        ("US", "OR", "Portland", "office", "employee_only", ()),
        (False, R_MISSING_ATTESTATIONS, False, False),
    ),
    (
        (
            "US",
            "OR",
            "Portland",
            "office",
            "employee_only",
            (J.ATTEST_COMPREHENSIVE_OPT_IN,),
        ),
        (True, R_OPEN, True, True),
    ),
    # Portland ME is government-only: no block
    (
        ("US", "ME", "Portland", "retail", "public_facing", ()),
        (True, R_OPEN, True, True),
    ),
    # Maryland: security-purpose attestation; Baltimore monitor-only adds nothing
    (
        ("US", "MD", "Annapolis", "retail", "public_facing", ()),
        (False, R_MISSING_ATTESTATIONS, False, False),
    ),
    (
        (
            "US",
            "MD",
            "Baltimore",
            "retail",
            "public_facing",
            (J.ATTEST_SECURITY_PURPOSE_ONLY,),
        ),
        (True, R_OPEN, True, True),
    ),
    # California: default tier with notices
    (
        ("US", "CA", "Los Angeles", "retail", "public_facing", ()),
        (True, R_OPEN, True, True),
    ),
    # Residential-private closed everywhere
    (
        ("US", "GA", "Atlanta", "residential", "residential_private", ()),
        (False, R_RESIDENTIAL_PRIVATE, False, False),
    ),
    (
        ("US", "TX", "Austin", "residential", "residential_private", ()),
        (False, R_RESIDENTIAL_PRIVATE, False, False),
    ),
]


@pytest.mark.parametrize(
    "site,expected",
    GATE_TABLE,
    ids=lambda v: "-".join(str(x) for x in v[:5]) if len(v) > 4 else None,
)
def test_gate_table(site, expected):
    country, region, city, site_type, audience, attestations = site
    d = evaluate_camera_gate(
        gate_input(
            country=country,
            region=region,
            city=city,
            site_type=site_type,
            audience=audience,
            attestations=frozenset(attestations),
        )
    )
    is_open, code, watchlist, unknown = expected
    assert (d.open, d.reason_code, d.watchlist_allowed, d.unknown_logging_allowed) == (
        is_open,
        code,
        watchlist,
        unknown,
    ), d.reason_text
    assert d.live_matching_allowed is is_open
    assert "\n" not in d.reason_text
    if not is_open:
        assert d.unlock_hint
        assert d.jurisdiction_keys


@pytest.mark.parametrize(
    "site,needle",
    [
        (
            ("US", "OR", "Portland", "retail"),
            "Blocked: Portland, OR public-facing camera — Portland City Code 34.10",
        ),
        (("DE", None, "Berlin", "retail"), "EU/EEA — GDPR Art. 9"),
        (
            ("US", "NY", "Buffalo", "k12_school"),
            "New York K-12 school — NYSED 2023 determination",
        ),
    ],
)
def test_gate_reason_text_names_law(site, needle):
    country, region, city, site_type = site
    d = evaluate_camera_gate(
        gate_input(country=country, region=region, city=city, site_type=site_type)
    )
    assert needle in d.reason_text


def test_consented_tier_reason_names_jurisdiction():
    d = evaluate_camera_gate(gate_input(region="TX", city="Houston"))
    assert d.reason_text == (
        "Blocked: Texas allows matching only on consented-population cameras — CUBI"
    )


def test_missing_attestation_text_lists_items():
    d = evaluate_camera_gate(
        gate_input(
            country="GB", region=None, city="Leeds", audience="consented_population"
        )
    )
    assert (
        "DPIA upload" in d.reason_text
        and "appropriate policy document" in d.reason_text
    )
    assert "United Kingdom" in d.reason_text
