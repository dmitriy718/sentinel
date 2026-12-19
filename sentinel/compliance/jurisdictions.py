"""Versioned jurisdiction rules table for face recognition (design §1, §2.6, v3 §D).

Each :class:`JurisdictionRule` is one row: a country base, a state/region overlay, a
city overlay, or a site-type overlay. :func:`resolve_rules` combines every row that
applies to a site into :class:`EffectiveRules`, always choosing the most restrictive
outcome:

* tier: the highest-ranked tier wins;
* retention caps: the minimum wins;
* notices and attestations: union;
* allowed enrollment bases: intersection, per label category;
* unknown-face logging: allowed only if every applicable row allows it.

The table is data, not legal advice. Rows whose ``notes`` contain "verify with
counsel" must be cleared by legal sign-off before release (design §I hard gates).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Literal

RULES_VERSION = "2026-12-14"

# --------------------------------------------------------------------------- vocab

TIER_DEFAULT_ON_ACK = "default_on_ack"
TIER_CONSENTED_ONLY = "consented_only"
TIER_BLOCKED_PUBLIC_1N = "blocked_public_1n"
TIER_DISABLED_1N = "disabled_1n"

#: Tiers ordered from least to most restrictive.
TIER_RANK: Mapping[str, int] = MappingProxyType(
    {
        TIER_DEFAULT_ON_ACK: 0,
        TIER_CONSENTED_ONLY: 1,
        TIER_BLOCKED_PUBLIC_1N: 2,
        TIER_DISABLED_1N: 3,
    }
)
TIERS = frozenset(TIER_RANK)

LABEL_CATEGORIES = ("employee", "vip", "visitor", "watchlist")

BASIS_WRITTEN_RELEASE = "written_release"
BASIS_CONSENT = "consent"
BASIS_EMPLOYMENT = "employment"
BASIS_INCIDENT = "incident"
BASES = frozenset(
    {BASIS_WRITTEN_RELEASE, BASIS_CONSENT, BASIS_EMPLOYMENT, BASIS_INCIDENT}
)

# Notice-kit items (design §1 "Notice kit").
NOTICE_ENTRANCE_SIGN = "entrance_sign"
NOTICE_NYC_DCWP_SIGN = "nyc_dcwp_sign"
NOTICE_PUBLIC_BIOMETRIC_POLICY = "public_biometric_policy"
NOTICE_EMPLOYEE_MONITORING = "employee_monitoring_notice"
NOTICE_CCPA_LIMIT_SPI = "ccpa_limit_spi_contact"
NOTICE_CO_BIOMETRIC_POLICY = "co_biometric_policy_wording"
NOTICE_UK_PRIVACY_INFORMATION = "uk_privacy_information"

# Owner attestations / uploads.
ATTEST_DPIA = "dpia_uploaded"
ATTEST_APPROPRIATE_POLICY = "appropriate_policy_document"
ATTEST_MHMDA = "mhmda_attestation"
ATTEST_SUBSTANTIAL_PUBLIC_INTEREST = "substantial_public_interest"
ATTEST_SECURITY_PURPOSE_ONLY = "security_purpose_only"
ATTEST_COMPREHENSIVE_OPT_IN = "comprehensive_law_opt_in_consent"

# Retention defaults (design §2.6).
DEFAULT_LOG_RETENTION_DAYS = 30
US_MAX_LOG_RETENTION_DAYS = 365
EU_UK_MAX_LOG_RETENTION_DAYS = 30
UNKNOWN_LOG_MAX_DAYS = 7
DEFAULT_WATCHLIST_DAYS = 90
MAX_WATCHLIST_DAYS = 365
DEFAULT_VISITOR_DAYS = 30

# Minors (v3 §D): verified parental consent is required as the basis under any label.
MINOR_REQUIRED_EVIDENCE = "verified_parental_consent"
MINOR_ACCEPTABLE_BASES = frozenset({BASIS_WRITTEN_RELEASE, BASIS_CONSENT})

VERIFY_WITH_COUNSEL = "verify with counsel"

CounselReviewStatus = Literal["reviewed", "pending_external_counsel"]
COUNSEL_STATUS_REVIEWED: CounselReviewStatus = "reviewed"
COUNSEL_STATUS_PENDING: CounselReviewStatus = "pending_external_counsel"
COUNSEL_REVIEW_STATUSES = frozenset({COUNSEL_STATUS_REVIEWED, COUNSEL_STATUS_PENDING})

EEA_COUNTRIES = frozenset(
    {
        # EU-27
        "AT",
        "BE",
        "BG",
        "HR",
        "CY",
        "CZ",
        "DK",
        "EE",
        "FI",
        "FR",
        "DE",
        "GR",
        "HU",
        "IE",
        "IT",
        "LV",
        "LT",
        "LU",
        "MT",
        "NL",
        "PL",
        "PT",
        "RO",
        "SK",
        "SI",
        "ES",
        "SE",
        # EEA EFTA states
        "IS",
        "LI",
        "NO",
    }
)

#: US states with a comprehensive consumer-privacy law treating biometric data as
#: sensitive data, other than those with their own row (CA, CO, MD, TX).
US_OTHER_COMPREHENSIVE_STATES = frozenset(
    {
        "VA",
        "CT",
        "UT",
        "OR",
        "MT",
        "IA",
        "IN",
        "TN",
        "DE",
        "NH",
        "NJ",
        "NE",
        "KY",
        "MN",
        "RI",
    }
)

NYC_CITY_NAMES = frozenset(
    {
        "new york",
        "new york city",
        "nyc",
        "city of new york",
        "manhattan",
        "brooklyn",
        "queens",
        "bronx",
        "the bronx",
        "staten island",
    }
)

US_STATE_NAMES: Mapping[str, str] = MappingProxyType(
    {
        "alabama": "AL",
        "alaska": "AK",
        "arizona": "AZ",
        "arkansas": "AR",
        "california": "CA",
        "colorado": "CO",
        "connecticut": "CT",
        "delaware": "DE",
        "district of columbia": "DC",
        "florida": "FL",
        "georgia": "GA",
        "hawaii": "HI",
        "idaho": "ID",
        "illinois": "IL",
        "indiana": "IN",
        "iowa": "IA",
        "kansas": "KS",
        "kentucky": "KY",
        "louisiana": "LA",
        "maine": "ME",
        "maryland": "MD",
        "massachusetts": "MA",
        "michigan": "MI",
        "minnesota": "MN",
        "mississippi": "MS",
        "missouri": "MO",
        "montana": "MT",
        "nebraska": "NE",
        "nevada": "NV",
        "new hampshire": "NH",
        "new jersey": "NJ",
        "new mexico": "NM",
        "new york": "NY",
        "north carolina": "NC",
        "north dakota": "ND",
        "ohio": "OH",
        "oklahoma": "OK",
        "oregon": "OR",
        "pennsylvania": "PA",
        "rhode island": "RI",
        "south carolina": "SC",
        "south dakota": "SD",
        "tennessee": "TN",
        "texas": "TX",
        "utah": "UT",
        "vermont": "VT",
        "virginia": "VA",
        "washington": "WA",
        "west virginia": "WV",
        "wisconsin": "WI",
        "wyoming": "WY",
    }
)

COUNTRY_ALIASES: Mapping[str, str] = MappingProxyType(
    {"UK": "GB", "USA": "US", "UNITED STATES": "US", "UNITED KINGDOM": "GB", "EL": "GR"}
)


# --------------------------------------------------------------------------- model


def _bases(**kwargs: Iterable[str]) -> Mapping[str, frozenset]:
    out = {cat: frozenset(kwargs.get(cat, ())) for cat in LABEL_CATEGORIES}
    unknown = set(kwargs) - set(LABEL_CATEGORIES)
    if unknown:
        raise ValueError(f"unknown label categories: {sorted(unknown)}")
    return MappingProxyType(out)


@dataclass(frozen=True)
class JurisdictionRule:
    """One row of the rules table.

    Applicability: a row applies when the site's country is in ``countries`` and,
    for each of ``regions`` / ``cities`` / ``site_types`` that is not ``None``, the
    site's value is in that set.
    """

    key: str
    display_name: str
    short_cite: str
    tier: str
    allowed_bases: Mapping[str, frozenset]
    unknown_logging_allowed: bool
    max_log_retention_days: int
    max_watchlist_days: int
    notice_requirements: tuple
    required_attestations: tuple
    citations: tuple
    effective_date: date
    notes: str = ""
    monitor_only: bool = False
    #: Non-``consented_population`` cameras stay closed even when the tier itself
    #: does not imply it (Illinois: public-facing blocked AND consented-only).
    consented_population_only: bool = False
    #: Extra attestations needed before the ``incident`` (watchlist) basis may be used.
    incident_requires: tuple = ()
    countries: frozenset = field(default_factory=frozenset)
    regions: frozenset | None = None
    cities: frozenset | None = None
    site_types: frozenset | None = None
    counsel_review_status: CounselReviewStatus = COUNSEL_STATUS_REVIEWED
    review_notes: str = ""

    def __post_init__(self) -> None:
        if self.tier not in TIERS:
            raise ValueError(f"{self.key}: unknown tier {self.tier!r}")
        for cat, bases in self.allowed_bases.items():
            if not set(bases) <= BASES:
                raise ValueError(
                    f"{self.key}: unknown basis in {cat}: {set(bases) - BASES}"
                )
        if self.counsel_review_status not in COUNSEL_REVIEW_STATUSES:
            raise ValueError(
                f"{self.key}: unknown counsel_review_status {self.counsel_review_status!r}"
            )
        if (
            VERIFY_WITH_COUNSEL in self.notes.lower()
            and self.counsel_review_status != COUNSEL_STATUS_PENDING
        ):
            object.__setattr__(self, "counsel_review_status", COUNSEL_STATUS_PENDING)

    def applies(
        self, country: str, region: str | None, city: str | None, site_type: str | None
    ) -> bool:
        if country not in self.countries:
            return False
        if self.regions is not None and region not in self.regions:
            return False
        if self.cities is not None and city not in self.cities:
            return False
        return not (self.site_types is not None and site_type not in self.site_types)

    @property
    def needs_counsel_review(self) -> bool:
        return (
            self.counsel_review_status == COUNSEL_STATUS_PENDING
            or VERIFY_WITH_COUNSEL in self.notes.lower()
        )


_US_BASES = _bases(
    employee={BASIS_WRITTEN_RELEASE, BASIS_CONSENT, BASIS_EMPLOYMENT},
    vip={BASIS_WRITTEN_RELEASE, BASIS_CONSENT},
    visitor={BASIS_WRITTEN_RELEASE, BASIS_CONSENT},
    watchlist={BASIS_INCIDENT},
)
_RELEASE_ONLY_NO_INCIDENT = _bases(
    employee={BASIS_WRITTEN_RELEASE},
    vip={BASIS_WRITTEN_RELEASE},
    visitor={BASIS_WRITTEN_RELEASE},
    watchlist=(),
)
_RELEASE_ONLY_WITH_INCIDENT = _bases(
    employee={BASIS_WRITTEN_RELEASE},
    vip={BASIS_WRITTEN_RELEASE},
    visitor={BASIS_WRITTEN_RELEASE},
    watchlist={BASIS_INCIDENT},
)
_CONSENT_BASED_WITH_INCIDENT = _bases(
    employee={BASIS_WRITTEN_RELEASE, BASIS_CONSENT, BASIS_EMPLOYMENT},
    vip={BASIS_WRITTEN_RELEASE, BASIS_CONSENT},
    visitor={BASIS_WRITTEN_RELEASE, BASIS_CONSENT},
    watchlist={BASIS_INCIDENT},
)
_NO_BASES = _bases()
_BASE_NOTICES = (
    NOTICE_ENTRANCE_SIGN,
    NOTICE_PUBLIC_BIOMETRIC_POLICY,
    NOTICE_EMPLOYEE_MONITORING,
)

# --------------------------------------------------------------------------- table

RULES: tuple = (
    # ---- United States base -------------------------------------------------
    JurisdictionRule(
        key="US",
        display_name="United States",
        short_cite="FTC Act §5",
        tier=TIER_DEFAULT_ON_ACK,
        allowed_bases=_US_BASES,
        unknown_logging_allowed=True,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=_BASE_NOTICES,
        required_attestations=(),
        citations=(
            "15 U.S.C. §45 (FTC Act §5)",
            (
                "FTC Policy Statement on Misuse of Biometric Information (May 18, 2023) "
                "https://www.ftc.gov/legal-library/browse/policy-statement-federal-trade-"
                "commission-biometric-information-section-5-federal-trade-commission"
            ),
            "FTC v. Rite Aid Corp., No. 2:23-cv-5023 (E.D. Pa. 2023) (stipulated order)",
        ),
        effective_date=date(2026, 12, 14),
        notes=(
            "Default tier for US states not listed: live 1:N on after one-click "
            "acknowledgement and notice kit. Unknown logging capped at 7 days."
        ),
        countries=frozenset({"US"}),
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline mapped to FTC Act §5 and 2023 Biometric Policy Statement.",
    ),
    # ---- Illinois ------------------------------------------------------------
    JurisdictionRule(
        key="US-IL",
        display_name="Illinois",
        short_cite="BIPA",
        tier=TIER_BLOCKED_PUBLIC_1N,
        consented_population_only=True,
        allowed_bases=_RELEASE_ONLY_NO_INCIDENT,
        unknown_logging_allowed=False,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=3 * 365,  # 740 ILCS 14/15(a): 3 years after last interaction
        notice_requirements=_BASE_NOTICES,
        required_attestations=(),
        citations=(
            (
                "740 ILCS 14/1 et seq. (Biometric Information Privacy Act) "
                "https://www.ilga.gov/legislation/ilcs/ilcs3.asp?ActID=3004&ChapterID=57"
            ),
            "740 ILCS 14/15(a) (public retention schedule; destroy within 3 years)",
            "740 ILCS 14/15(b) (informed written release before collection)",
        ),
        effective_date=date(2008, 10, 3),
        notes=(
            "Public-facing 1:N hard-blocked (written release cannot be obtained from "
            "passers-by). Consented-population cameras only, with a written release "
            "for every enrolled person. Incident basis disallowed, so watchlists are off."
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"IL"}),
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline mapped to 740 ILCS 14/15(a)-(b) (BIPA); public-facing hard-blocked.",
    ),
    # ---- Texas ---------------------------------------------------------------
    JurisdictionRule(
        key="US-TX",
        display_name="Texas",
        short_cite="CUBI",
        tier=TIER_CONSENTED_ONLY,
        allowed_bases=_RELEASE_ONLY_NO_INCIDENT,
        unknown_logging_allowed=False,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=365,  # §503.001(c)(3): destroy within 1 year of purpose expiring
        notice_requirements=_BASE_NOTICES,
        required_attestations=(),
        citations=(
            (
                "Tex. Bus. & Com. Code §503.001 (Capture or Use of Biometric Identifier) "
                "https://statutes.capitol.texas.gov/Docs/BC/htm/BC.503.htm"
            ),
            "Tex. Bus. & Com. Code §541.101 (TDPSA; biometric data is sensitive data)",
        ),
        effective_date=date(2009, 9, 1),
        notes="Consent before capture for a commercial purpose. Incident basis disallowed.",
        countries=frozenset({"US"}),
        regions=frozenset({"TX"}),
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline mapped to Tex. Bus. & Com. Code §503.001 (CUBI) and TDPSA.",
    ),
    # ---- Washington ----------------------------------------------------------
    JurisdictionRule(
        key="US-WA",
        display_name="Washington",
        short_cite="RCW 19.375 / MHMDA",
        tier=TIER_CONSENTED_ONLY,
        allowed_bases=_RELEASE_ONLY_WITH_INCIDENT,
        unknown_logging_allowed=False,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=_BASE_NOTICES,
        required_attestations=(ATTEST_MHMDA,),
        incident_requires=(ATTEST_MHMDA,),
        citations=(
            (
                "RCW 19.375 (Biometric identifiers) "
                "https://app.leg.wa.gov/RCW/default.aspx?cite=19.375"
            ),
            "RCW 19.375.010(4), 19.375.020(7) (security purpose exception)",
            (
                "RCW 19.373 (My Health My Data Act) "
                "https://app.leg.wa.gov/RCW/default.aspx?cite=19.373"
            ),
        ),
        effective_date=date(2024, 3, 31),
        notes=(
            "Incident basis allowed under the RCW 19.375 security exception, only with "
            "an MHMDA attestation (MHMDA treats biometric data as consumer health data "
            "and has no equivalent security carve-out for collection). "
            + VERIFY_WITH_COUNSEL
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"WA"}),
        counsel_review_status=COUNSEL_STATUS_PENDING,
        review_notes=(
            "Pending external counsel verification of RCW 19.375 security exception interaction "
            "with Washington My Health My Data Act (RCW 19.373) biometric scope."
        ),
    ),
    # ---- Colorado ------------------------------------------------------------
    JurisdictionRule(
        key="US-CO",
        display_name="Colorado",
        short_cite="C.R.S. 6-1-1314",
        tier=TIER_CONSENTED_ONLY,
        allowed_bases=_RELEASE_ONLY_NO_INCIDENT,
        unknown_logging_allowed=False,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=2
        * 365,  # 6-1-1314(2)(a)(III): 24 months after last interaction
        notice_requirements=_BASE_NOTICES + (NOTICE_CO_BIOMETRIC_POLICY,),
        required_attestations=(),
        citations=(
            (
                "C.R.S. §6-1-1314 (HB24-1130, biometric identifier protections) "
                "https://leg.colorado.gov/bills/hb24-1130"
            ),
            "C.R.S. §6-1-1301 et seq. (Colorado Privacy Act)",
        ),
        effective_date=date(2025, 7, 1),
        notes=(
            "Consent before collection, public written retention policy, deletion at "
            "earliest of purpose satisfied / 24 months inactivity / 45 days after no "
            "longer necessary. Incident basis disallowed."
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"CO"}),
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline mapped to C.R.S. §6-1-1314 (HB24-1130) biometric requirements.",
    ),
    # ---- Maryland ------------------------------------------------------------
    JurisdictionRule(
        key="US-MD",
        display_name="Maryland",
        short_cite="MODPA",
        tier=TIER_DEFAULT_ON_ACK,
        allowed_bases=_CONSENT_BASED_WITH_INCIDENT,
        unknown_logging_allowed=True,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=_BASE_NOTICES,
        required_attestations=(ATTEST_SECURITY_PURPOSE_ONLY,),
        citations=(
            "Md. Code, Com. Law §14-4601 et seq. (Maryland Online Data Privacy Act)",
            "Md. Code, Com. Law §14-4607 (sensitive data only where strictly necessary)",
        ),
        effective_date=date(2025, 10, 1),
        notes=(
            "Restricted to the security purpose (owner attests). MODPA permits "
            "sensitive-data processing only where strictly necessary; consent cannot "
            "cure. " + VERIFY_WITH_COUNSEL
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"MD"}),
        counsel_review_status=COUNSEL_STATUS_PENDING,
        review_notes=(
            "Pending external counsel verification of MODPA §14-4607 strict-necessity standard "
            "for security-purpose facial recognition processing."
        ),
    ),
    JurisdictionRule(
        key="US-MD-BALTIMORE",
        display_name="Baltimore, MD",
        short_cite="Baltimore Ord. 21-038 (expired)",
        tier=TIER_DEFAULT_ON_ACK,
        monitor_only=True,
        allowed_bases=_CONSENT_BASED_WITH_INCIDENT,
        unknown_logging_allowed=True,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=(),
        required_attestations=(),
        citations=(
            (
                "Baltimore City Council Bill 21-0001 / Ordinance 21-038 (private-sector "
                "facial recognition ban; sunset Dec 31, 2022)"
            ),
        ),
        effective_date=date(2022, 12, 31),
        notes=(
            "Monitor row: the private-sector ban expired on its sunset date and was not "
            "renewed. No added restriction; re-check before each rules release. "
            + VERIFY_WITH_COUNSEL
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"MD"}),
        cities=frozenset({"baltimore", "baltimore city"}),
        counsel_review_status=COUNSEL_STATUS_PENDING,
        review_notes=(
            "Pending external counsel confirmation that Baltimore Ord. 21-038 sunset (Dec 31, 2022) "
            "remains unrenewed and no successor local ordinance applies."
        ),
    ),
    # ---- New York ------------------------------------------------------------
    JurisdictionRule(
        key="US-NY",
        display_name="New York",
        short_cite="N.Y. law",
        tier=TIER_DEFAULT_ON_ACK,
        allowed_bases=_US_BASES,
        unknown_logging_allowed=True,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=_BASE_NOTICES,
        required_attestations=(),
        citations=(
            "N.Y. Gen. Bus. Law §899-aa (biometric data in breach notification)",
            "N.Y. Labor Law §201-a (employee fingerprinting restriction)",
        ),
        effective_date=date(2020, 3, 21),
        notes="No statewide private-sector biometric privacy statute; overlays below apply.",
        countries=frozenset({"US"}),
        regions=frozenset({"NY"}),
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline; NYC commercial and NY K-12 overlays enforce stricter local rules.",
    ),
    JurisdictionRule(
        key="US-NY-NYC",
        display_name="New York City",
        short_cite="NYC Admin. Code §22-1202",
        tier=TIER_DEFAULT_ON_ACK,
        allowed_bases=_US_BASES,
        unknown_logging_allowed=False,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=(NOTICE_NYC_DCWP_SIGN,),
        required_attestations=(),
        citations=(
            (
                "N.Y.C. Admin. Code §§22-1201–22-1205 (Biometric Identifier Information) "
                "https://codelibrary.amlegal.com/codes/newyorkcity/latest/NYCadmin/0-0-0-"
                "45491"
            ),
            "6 RCNY §6-61 (DCWP biometric signage rule)",
        ),
        effective_date=date(2021, 7, 9),
        notes=(
            "Commercial establishments must post the DCWP sign at every customer "
            "entrance; sale/sharing of biometric identifiers prohibited. Unknown "
            "logging disabled by design."
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"NY"}),
        cities=NYC_CITY_NAMES,
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline mapped to NYC Admin. Code §§22-1201–22-1205 and 6 RCNY §6-61.",
    ),
    JurisdictionRule(
        key="US-NY-K12",
        display_name="New York K-12 school",
        short_cite="NYSED 2023 determination",
        tier=TIER_DISABLED_1N,
        allowed_bases=_NO_BASES,
        unknown_logging_allowed=False,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=0,
        notice_requirements=(),
        required_attestations=(),
        citations=(
            (
                "N.Y. State Technology Law §106-b (biometric identifying technology in "
                "schools)"
            ),
            (
                "NYSED Commissioner's Determination on Biometric Identifying Technology in "
                "Schools (Sept. 27, 2023) "
                "https://www.nysed.gov/news/2023/state-education-department-issues-"
                "determination-biometric-identifying-technology-schools"
            ),
        ),
        effective_date=date(2023, 9, 27),
        notes=(
            "Schools may not purchase or use facial recognition technology. Blocked for "
            "every camera audience at a K-12 site. " + VERIFY_WITH_COUNSEL
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"NY"}),
        site_types=frozenset({"k12_school"}),
        counsel_review_status=COUNSEL_STATUS_PENDING,
        review_notes=(
            "Pending external counsel verification of NY State Tech. Law §106-b and NYSED Sept. 27, 2023 "
            "determination scope across private vs. public K-12 sites (conservatively blocked for all K-12)."
        ),
    ),
    # ---- Oregon / Portland ---------------------------------------------------
    JurisdictionRule(
        key="US-OR-PORTLAND",
        display_name="Portland, OR",
        short_cite="Portland City Code 34.10",
        tier=TIER_BLOCKED_PUBLIC_1N,
        allowed_bases=_US_BASES,
        unknown_logging_allowed=True,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=(),
        required_attestations=(),
        citations=(
            (
                "Portland City Code Ch. 34.10 (Prohibit the Use of Face Recognition "
                "Technologies by Private Entities in Places of Public Accommodation) "
                "https://www.portland.gov/code/34/10"
            ),
        ),
        effective_date=date(2021, 1, 1),
        notes=(
            "Public-facing cameras are treated as places of public accommodation and "
            "hard-blocked. Employee-only and consented-population cameras follow the "
            "Oregon row. Portland ME and San Francisco bans are government-only."
        ),
        countries=frozenset({"US"}),
        regions=frozenset({"OR"}),
        cities=frozenset({"portland"}),
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline mapped to Portland City Code Ch. 34.10 public-accommodation ban.",
    ),
    # ---- California ----------------------------------------------------------
    JurisdictionRule(
        key="US-CA",
        display_name="California",
        short_cite="CCPA/CPRA",
        tier=TIER_DEFAULT_ON_ACK,
        allowed_bases=_US_BASES,
        unknown_logging_allowed=True,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=_BASE_NOTICES + (NOTICE_CCPA_LIMIT_SPI,),
        required_attestations=(),
        citations=(
            "Cal. Civ. Code §1798.100 et seq. (CCPA as amended by CPRA)",
            "Cal. Civ. Code §1798.121 (right to limit use of sensitive personal information)",
            "Cal. Civ. Code §1798.140(ae) (biometric information is sensitive PI)",
        ),
        effective_date=date(2023, 1, 1),
        notes="Notice at collection plus a 'Limit the Use of My SPI' contact line.",
        countries=frozenset({"US"}),
        regions=frozenset({"CA"}),
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline mapped to CCPA/CPRA Cal. Civ. Code §§1798.100, 1798.121, 1798.140(ae).",
    ),
    # ---- Other comprehensive-privacy-law states ------------------------------
    JurisdictionRule(
        key="US-COMPREHENSIVE",
        display_name="US comprehensive-privacy-law state",
        short_cite="state comprehensive privacy law",
        tier=TIER_DEFAULT_ON_ACK,
        allowed_bases=_CONSENT_BASED_WITH_INCIDENT,
        unknown_logging_allowed=True,
        max_log_retention_days=US_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=_BASE_NOTICES,
        required_attestations=(ATTEST_COMPREHENSIVE_OPT_IN,),
        citations=(
            "Va. Code §59.1-575 et seq. (VCDPA)",
            "Conn. Gen. Stat. §42-515 et seq. (CTDPA)",
            "Utah Code §13-61-101 et seq. (UCPA)",
            "Or. Rev. Stat. §646A.570 et seq. (OCPA)",
            (
                "IAPP US State Privacy Legislation Tracker "
                "https://iapp.org/resources/article/us-state-privacy-legislation-tracker/"
            ),
        ),
        effective_date=date(2023, 1, 1),
        notes=(
            "Biometric data is sensitive data: the owner attests that either the law's "
            "applicability threshold is not met or opt-in consent is obtained. "
            "Restricted to the security purpose. State list and effective dates vary. "
            + VERIFY_WITH_COUNSEL
        ),
        countries=frozenset({"US"}),
        regions=US_OTHER_COMPREHENSIVE_STATES,
        counsel_review_status=COUNSEL_STATUS_PENDING,
        review_notes=(
            "Pending external counsel verification of state list, applicability thresholds, effective dates, "
            "and opt-in sensitive-data consent requirements across covered US states."
        ),
    ),
    # ---- United Kingdom ------------------------------------------------------
    JurisdictionRule(
        key="GB",
        display_name="United Kingdom",
        short_cite="UK GDPR Art. 9 / DPA 2018",
        tier=TIER_CONSENTED_ONLY,
        allowed_bases=_RELEASE_ONLY_WITH_INCIDENT,
        unknown_logging_allowed=False,
        max_log_retention_days=EU_UK_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=MAX_WATCHLIST_DAYS,
        notice_requirements=(
            NOTICE_ENTRANCE_SIGN,
            NOTICE_PUBLIC_BIOMETRIC_POLICY,
            NOTICE_EMPLOYEE_MONITORING,
            NOTICE_UK_PRIVACY_INFORMATION,
        ),
        required_attestations=(ATTEST_DPIA, ATTEST_APPROPRIATE_POLICY),
        incident_requires=(ATTEST_SUBSTANTIAL_PUBLIC_INTEREST,),
        citations=(
            "UK GDPR Art. 9 (special category data)",
            (
                "Data Protection Act 2018 s.10 and Sch. 1 Part 2 para. 10 (preventing or "
                "detecting unlawful acts) https://www.legislation.gov.uk/ukpga/2018/12/schedule/1"
            ),
            "Data Protection Act 2018 Sch. 1 Part 4 (appropriate policy document)",
            (
                "ICO, Biometric data guidance (2024) https://ico.org.uk/for-organisations/"
                "uk-gdpr-guidance-and-resources/lawful-basis/biometric-data-guidance-"
                "biometric-recognition/"
            ),
        ),
        effective_date=date(2018, 5, 25),
        notes=(
            "Consented tier with DPIA upload and appropriate policy document. Incident "
            "basis only with a substantial-public-interest condition. Watchlist cap of "
            "365 days is a product cap, not statutory. " + VERIFY_WITH_COUNSEL
        ),
        countries=frozenset({"GB"}),
        counsel_review_status=COUNSEL_STATUS_PENDING,
        review_notes=(
            "Pending external UK counsel verification of UK GDPR Art. 9, DPA 2018 Sch. 1 substantial "
            "public interest condition, DPIA/APD requirements, and 365-day product watchlist cap."
        ),
    ),
    # ---- EU / EEA ------------------------------------------------------------
    JurisdictionRule(
        key="EU",
        display_name="EU/EEA",
        short_cite="GDPR Art. 9",
        tier=TIER_DISABLED_1N,
        allowed_bases=_NO_BASES,
        unknown_logging_allowed=False,
        max_log_retention_days=EU_UK_MAX_LOG_RETENTION_DAYS,
        max_watchlist_days=0,
        notice_requirements=(),
        required_attestations=(),
        citations=(
            (
                "Regulation (EU) 2016/679 (GDPR) Art. 9 "
                "https://eur-lex.europa.eu/eli/reg/2016/679/oj"
            ),
            (
                "Regulation (EU) 2024/1689 (AI Act) Art. 5 and Annex III point 1(a) "
                "https://eur-lex.europa.eu/eli/reg/2024/1689/oj"
            ),
            "EDPB Guidelines 3/2019 on processing of personal data through video devices",
        ),
        effective_date=date(2018, 5, 25),
        notes=(
            "Live 1:N matching disabled. A cooperative 1:1 verification mode is a "
            "future item (AI Act roadmap)."
        ),
        countries=EEA_COUNTRIES,
        counsel_review_status=COUNSEL_STATUS_REVIEWED,
        review_notes="Internal statutory baseline; live 1:N disabled across all EU/EEA member states under GDPR Art. 9 / EU AI Act.",
    ),
)

RULES_BY_KEY: Mapping[str, JurisdictionRule] = MappingProxyType(
    {r.key: r for r in RULES}
)


# --------------------------------------------------------------------------- resolve


@dataclass(frozen=True)
class EffectiveRules:
    """The combined, most-restrictive rules for one site."""

    country: str
    region: str | None
    city: str | None
    site_type: str | None
    supported: bool
    tier: str
    #: Public-facing cameras closed (``blocked_public_1n`` or ``disabled_1n``).
    public_facing_blocked: bool
    #: Only ``consented_population`` cameras may match.
    consented_population_only: bool
    #: 1:N matching disabled for every camera audience.
    disabled: bool
    allowed_bases: Mapping[str, frozenset]
    unknown_logging_allowed: bool
    unknown_log_max_days: int
    default_log_retention_days: int
    max_log_retention_days: int
    default_watchlist_days: int
    max_watchlist_days: int
    notice_requirements: frozenset
    required_attestations: frozenset
    incident_requires: frozenset
    citations: tuple
    rule_keys: tuple
    monitor_keys: tuple
    #: Which rule set each restriction: "disabled" / "public_block" / "consent" / attestation.
    sources: Mapping[str, str]
    rules_version: str = RULES_VERSION

    def rule(self, key: str) -> JurisdictionRule:
        return RULES_BY_KEY[key]

    @property
    def incident_basis_allowed(self) -> bool:
        return BASIS_INCIDENT in self.allowed_bases.get("watchlist", frozenset())

    @property
    def pending_counsel_rule_keys(self) -> tuple[str, ...]:
        return tuple(k for k in self.rule_keys if RULES_BY_KEY[k].needs_counsel_review)

    @property
    def needs_counsel_review(self) -> bool:
        return bool(self.pending_counsel_rule_keys)

    @property
    def counsel_review_status(self) -> CounselReviewStatus:
        return COUNSEL_STATUS_PENDING if self.needs_counsel_review else COUNSEL_STATUS_REVIEWED


def normalize_country(country: str | None) -> str:
    c = (country or "").strip().upper()
    return COUNTRY_ALIASES.get(c, c)


def normalize_region(country: str, region: str | None) -> str | None:
    if region is None:
        return None
    r = region.strip()
    if not r:
        return None
    upper = r.upper()
    if "-" in upper and upper.split("-", 1)[0] == country:
        upper = upper.split("-", 1)[1]
    if country == "US":
        return US_STATE_NAMES.get(r.lower(), upper)
    return upper


def normalize_city(city: str | None) -> str | None:
    if city is None:
        return None
    c = " ".join(city.strip().lower().replace(".", "").split())
    return c or None


def resolve_rules(
    country: str,
    region: str | None = None,
    city: str | None = None,
    site_type: str | None = None,
) -> EffectiveRules:
    """Combine every applicable row into the most-restrictive effective rules.

    A country with no row resolves to ``supported=False`` and ``disabled_1n``: there is
    no silent default (design §1).
    """
    c = normalize_country(country)
    r = normalize_region(c, region)
    ci = normalize_city(city)
    st = (site_type or "").strip().lower() or None
    matched = [rule for rule in RULES if rule.applies(c, r, ci, st)]

    if not matched:
        return EffectiveRules(
            country=c,
            region=r,
            city=ci,
            site_type=st,
            supported=False,
            tier=TIER_DISABLED_1N,
            public_facing_blocked=True,
            consented_population_only=True,
            disabled=True,
            allowed_bases=_NO_BASES,
            unknown_logging_allowed=False,
            unknown_log_max_days=0,
            default_log_retention_days=0,
            max_log_retention_days=0,
            default_watchlist_days=0,
            max_watchlist_days=0,
            notice_requirements=frozenset(),
            required_attestations=frozenset(),
            incident_requires=frozenset(),
            citations=(),
            rule_keys=(),
            monitor_keys=(),
            sources=MappingProxyType({}),
        )

    tier_rule = max(matched, key=lambda x: TIER_RANK[x.tier])
    tier = tier_rule.tier
    sources: dict = {}
    disabled_rules = [x for x in matched if x.tier == TIER_DISABLED_1N]
    public_rules = [
        x for x in matched if TIER_RANK[x.tier] >= TIER_RANK[TIER_BLOCKED_PUBLIC_1N]
    ]
    consent_rules = [
        x
        for x in matched
        if x.tier in (TIER_CONSENTED_ONLY, TIER_DISABLED_1N)
        or x.consented_population_only
    ]
    if disabled_rules:
        sources["disabled"] = disabled_rules[-1].key
    if public_rules:
        # Prefer a non-disabled row (more specific explanation, e.g. BIPA, Portland).
        pr = [
            x for x in public_rules if x.tier == TIER_BLOCKED_PUBLIC_1N
        ] or public_rules
        sources["public_block"] = pr[-1].key
    if consent_rules:
        cr = [x for x in consent_rules if x.tier != TIER_DISABLED_1N] or consent_rules
        sources["consent"] = cr[-1].key

    allowed = {}
    for cat in LABEL_CATEGORIES:
        s = set(BASES)
        for x in matched:
            s &= set(x.allowed_bases.get(cat, frozenset()))
        allowed[cat] = frozenset(s)

    attestations: set = set()
    for x in matched:
        for a in x.required_attestations:
            attestations.add(a)
            sources.setdefault(f"attest:{a}", x.key)
    incident_requires = frozenset(a for x in matched for a in x.incident_requires)

    unknown_ok = all(x.unknown_logging_allowed for x in matched) and not disabled_rules
    max_log = min(x.max_log_retention_days for x in matched)
    max_wl = min(min(x.max_watchlist_days for x in matched), MAX_WATCHLIST_DAYS)
    if BASIS_INCIDENT not in allowed["watchlist"]:
        max_wl = 0

    citations: list = []
    for x in matched:
        for cit in x.citations:
            if cit not in citations:
                citations.append(cit)

    return EffectiveRules(
        country=c,
        region=r,
        city=ci,
        site_type=st,
        supported=True,
        tier=tier,
        public_facing_blocked=bool(public_rules),
        consented_population_only=bool(consent_rules),
        disabled=bool(disabled_rules),
        allowed_bases=MappingProxyType(allowed),
        unknown_logging_allowed=unknown_ok,
        unknown_log_max_days=UNKNOWN_LOG_MAX_DAYS if unknown_ok else 0,
        default_log_retention_days=min(DEFAULT_LOG_RETENTION_DAYS, max_log),
        max_log_retention_days=max_log,
        default_watchlist_days=min(DEFAULT_WATCHLIST_DAYS, max_wl),
        max_watchlist_days=max_wl,
        notice_requirements=frozenset(
            n for x in matched for n in x.notice_requirements
        ),
        required_attestations=frozenset(attestations),
        incident_requires=incident_requires,
        citations=tuple(citations),
        rule_keys=tuple(x.key for x in matched),
        monitor_keys=tuple(x.key for x in matched if x.monitor_only),
        sources=MappingProxyType(sources),
    )


# --------------------------------------------------------------------------- helpers


def is_basis_allowed(
    rules: EffectiveRules,
    label: str,
    basis: str,
    *,
    subject_is_minor: bool = False,
    parental_consent_verified: bool = False,
    attestations: Iterable[str] = (),
) -> bool:
    """Whether ``basis`` may be recorded for an enrollment under ``label``.

    Minors (v3 §D): verified parental consent is required as the basis under any
    label, so only consent/written-release bases count, and only when the parental
    consent has been verified. The ``incident`` basis additionally needs the
    jurisdiction's ``incident_requires`` attestations.
    """
    if label not in LABEL_CATEGORIES:
        raise ValueError(f"unknown label category {label!r}")
    if basis not in rules.allowed_bases.get(label, frozenset()):
        return False
    if basis == BASIS_INCIDENT and not rules.incident_requires <= set(attestations):
        return False
    if subject_is_minor:
        return parental_consent_verified and basis in MINOR_ACCEPTABLE_BASES
    return True


def minor_enrollment_requirements(rules: EffectiveRules, label: str) -> dict:
    """What a minor's enrollment under ``label`` needs here (for UI and API checks)."""
    if label not in LABEL_CATEGORIES:
        raise ValueError(f"unknown label category {label!r}")
    bases = rules.allowed_bases.get(label, frozenset()) & MINOR_ACCEPTABLE_BASES
    return {
        "required_evidence": MINOR_REQUIRED_EVIDENCE,
        "allowed_bases": frozenset(bases),
        "allowed": bool(bases),
    }


def clamp_log_retention(rules: EffectiveRules, requested_days: int) -> int:
    return max(0, min(int(requested_days), rules.max_log_retention_days))


def clamp_watchlist_days(rules: EffectiveRules, requested_days: int) -> int:
    return max(0, min(int(requested_days), rules.max_watchlist_days))


def clamp_unknown_log_days(rules: EffectiveRules, requested_days: int) -> int:
    return max(0, min(int(requested_days), rules.unknown_log_max_days))


def _escape_md_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").strip()


def _format_audience_posture(rule: JurisdictionRule) -> str:
    if rule.tier == TIER_DISABLED_1N:
        return "`disabled_1n` (all audiences blocked)"
    if rule.tier == TIER_BLOCKED_PUBLIC_1N and rule.consented_population_only:
        return "`blocked_public_1n` + `consented_population` only"
    if rule.tier == TIER_BLOCKED_PUBLIC_1N:
        return "`blocked_public_1n` (employee_only / consented_population)"
    if rule.tier == TIER_CONSENTED_ONLY:
        return "`consented_only` (`consented_population` only)"
    return "`default_on_ack` (public_facing / employee_only / consented_population)"


def _format_bases(rule: JurisdictionRule) -> str:
    parts = []
    for cat in LABEL_CATEGORIES:
        bases = sorted(rule.allowed_bases.get(cat, frozenset()))
        parts.append(f"{cat}: {', '.join(bases) if bases else 'none'}")
    return "; ".join(parts)


def _format_auto_enroll_posture(rule: JurisdictionRule) -> str:
    if rule.tier == TIER_DISABLED_1N:
        return "Blocked (`disabled_1n`)"
    if "US" not in rule.countries:
        return "Blocked (US sites only)"
    return "Consented-population cameras only (US site + dual-control attestation + daily cap)"


def export_jurisdiction_policy_matrix_markdown() -> str:
    """Render a deterministic Markdown legal-policy matrix for all supported jurisdictions."""
    total = len(RULES)
    pending = [r for r in RULES if r.needs_counsel_review]
    reviewed = [r for r in RULES if not r.needs_counsel_review]

    lines: list[str] = [
        "# Jurisdiction Face-Recognition Policy Matrix",
        "",
        f"> **Rules Version:** `{RULES_VERSION}`  ",
        f"> **Supported Rule Rows:** {total} total (`{len(reviewed)}` `reviewed` internal statutory baseline; "
        f"`{len(pending)}` `pending_external_counsel`)  ",
        "> **Disclaimer:** This matrix is generated directly from `sentinel/compliance/jurisdictions.py` and is **not legal advice**. "
        "Rows marked `pending_external_counsel` correspond to rules flagged `VERIFY_WITH_COUNSEL` and have **not** received external legal sign-off; "
        "they remain release gates until cleared by qualified counsel.",
        "",
        "## Summary",
        "",
        f"- **Internal statutory baseline (`reviewed`):** {', '.join(f'`{r.key}`' for r in reviewed)}",
        f"- **Pending external counsel sign-off (`pending_external_counsel`):** {', '.join(f'`{r.key}`' for r in pending)}",
        "- **Unsupported countries:** Fail closed (`supported=False`, `disabled_1n`, zero retention/matching).",
        "- **Residential-private cameras:** Closed for live 1:N matching in every jurisdiction; owner must reclassify to `consented_population` once written releases are collected.",
        "- **Minors:** Require `verified_parental_consent` under `written_release` or `consent` bases only (incident and employment bases are never permitted for minors).",
        "",
        "## Supported Jurisdictions Matrix",
        "",
        "| Key | Jurisdiction | Short Cite | Effective Date | Tier & Audience Posture | Notices | Attestations & Incident Prereqs | Enrollment & Release Bases | Retention Caps (Log / Watchlist / Unknown) | Auto-Enroll Posture | Counsel Review Status | Review Notes |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for rule in RULES:
        notices = (
            ", ".join(f"`{n}`" for n in rule.notice_requirements)
            if rule.notice_requirements
            else "None"
        )
        attest_parts = []
        if rule.required_attestations:
            attest_parts.append(
                "Required: " + ", ".join(f"`{a}`" for a in rule.required_attestations)
            )
        if rule.incident_requires:
            attest_parts.append(
                "Incident: " + ", ".join(f"`{a}`" for a in rule.incident_requires)
            )
        attest_str = "; ".join(attest_parts) if attest_parts else "None"

        unk_str = f"{UNKNOWN_LOG_MAX_DAYS}d" if rule.unknown_logging_allowed else "Disabled"
        wl_str = (
            f"{rule.max_watchlist_days}d (product cap {MAX_WATCHLIST_DAYS}d)"
            if rule.max_watchlist_days > MAX_WATCHLIST_DAYS
            else f"{rule.max_watchlist_days}d"
        )
        retention_str = f"{rule.max_log_retention_days}d / {wl_str} / {unk_str}"
        status_cell = f"`{rule.counsel_review_status}`"
        if rule.monitor_only:
            status_cell += " (monitor-only)"

        row = [
            f"`{rule.key}`",
            _escape_md_cell(rule.display_name),
            _escape_md_cell(rule.short_cite),
            rule.effective_date.isoformat(),
            _escape_md_cell(_format_audience_posture(rule)),
            _escape_md_cell(notices),
            _escape_md_cell(attest_str),
            _escape_md_cell(_format_bases(rule)),
            _escape_md_cell(retention_str),
            _escape_md_cell(_format_auto_enroll_posture(rule)),
            status_cell,
            _escape_md_cell(rule.review_notes or rule.notes),
        ]
        lines.append("| " + " | ".join(row) + " |")

    lines.extend(
        [
            "",
            "## Pending External Counsel Sign-Off Checklist",
            "",
            "The following rules are explicitly marked `pending_external_counsel` (`VERIFY_WITH_COUNSEL`) and have **not** been independently signed off by external counsel:",
            "",
        ]
    )

    for rule in pending:
        lines.append(f"### `{rule.key}` — {rule.display_name} ({rule.short_cite})")
        lines.append("")
        lines.append(f"- **Counsel Review Status:** `{rule.counsel_review_status}`")
        lines.append(f"- **Effective Date:** `{rule.effective_date.isoformat()}`")
        lines.append(f"- **Tier:** `{rule.tier}`" + (" (`monitor_only=True`)" if rule.monitor_only else ""))
        lines.append(f"- **Review Action Needed:** {rule.review_notes}")
        lines.append(f"- **Rule Notes:** {rule.notes}")
        lines.append("- **Statutory / Regulatory Citations:**")
        for citation in rule.citations:
            lines.append(f"  - {citation}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
