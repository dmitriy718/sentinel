# Jurisdiction Face-Recognition Policy Matrix

> **Rules Version:** `2026-12-14`  
> **Supported Rule Rows:** 15 total (`9` `reviewed` internal statutory baseline; `6` `pending_external_counsel`)  
> **Disclaimer:** This matrix is generated directly from `sentinel/compliance/jurisdictions.py` and is **not legal advice**. Rows marked `pending_external_counsel` correspond to rules flagged `VERIFY_WITH_COUNSEL` and have **not** received external legal sign-off; they remain release gates until cleared by qualified counsel.

## Summary

- **Internal statutory baseline (`reviewed`):** `US`, `US-IL`, `US-TX`, `US-CO`, `US-NY`, `US-NY-NYC`, `US-OR-PORTLAND`, `US-CA`, `EU`
- **Pending external counsel sign-off (`pending_external_counsel`):** `US-WA`, `US-MD`, `US-MD-BALTIMORE`, `US-NY-K12`, `US-COMPREHENSIVE`, `GB`
- **Unsupported countries:** Fail closed (`supported=False`, `disabled_1n`, zero retention/matching).
- **Residential-private cameras:** Closed for live 1:N matching in every jurisdiction; owner must reclassify to `consented_population` once written releases are collected.
- **Minors:** Require `verified_parental_consent` under `written_release` or `consent` bases only (incident and employment bases are never permitted for minors).

## Supported Jurisdictions Matrix

| Key | Jurisdiction | Short Cite | Effective Date | Tier & Audience Posture | Notices | Attestations & Incident Prereqs | Enrollment & Release Bases | Retention Caps (Log / Watchlist / Unknown) | Auto-Enroll Posture | Counsel Review Status | Review Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `US` | United States | FTC Act §5 | 2026-12-14 | `default_on_ack` (public_facing / employee_only / consented_population) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice` | None | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / 7d | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline mapped to FTC Act §5 and 2023 Biometric Policy Statement. |
| `US-IL` | Illinois | BIPA | 2008-10-03 | `blocked_public_1n` + `consented_population` only | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice` | None | employee: written_release; vip: written_release; visitor: written_release; watchlist: none | 365d / 1095d (product cap 365d) / Disabled | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline mapped to 740 ILCS 14/15(a)-(b) (BIPA); public-facing hard-blocked. |
| `US-TX` | Texas | CUBI | 2009-09-01 | `consented_only` (`consented_population` only) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice` | None | employee: written_release; vip: written_release; visitor: written_release; watchlist: none | 365d / 365d / Disabled | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline mapped to Tex. Bus. & Com. Code §503.001 (CUBI) and TDPSA. |
| `US-WA` | Washington | RCW 19.375 / MHMDA | 2024-03-31 | `consented_only` (`consented_population` only) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice` | Required: `mhmda_attestation`; Incident: `mhmda_attestation` | employee: written_release; vip: written_release; visitor: written_release; watchlist: incident | 365d / 365d / Disabled | Consented-population cameras only (US site + dual-control attestation + daily cap) | `pending_external_counsel` | Pending external counsel verification of RCW 19.375 security exception interaction with Washington My Health My Data Act (RCW 19.373) biometric scope. |
| `US-CO` | Colorado | C.R.S. 6-1-1314 | 2025-07-01 | `consented_only` (`consented_population` only) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice`, `co_biometric_policy_wording` | None | employee: written_release; vip: written_release; visitor: written_release; watchlist: none | 365d / 730d (product cap 365d) / Disabled | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline mapped to C.R.S. §6-1-1314 (HB24-1130) biometric requirements. |
| `US-MD` | Maryland | MODPA | 2025-10-01 | `default_on_ack` (public_facing / employee_only / consented_population) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice` | Required: `security_purpose_only` | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / 7d | Consented-population cameras only (US site + dual-control attestation + daily cap) | `pending_external_counsel` | Pending external counsel verification of MODPA §14-4607 strict-necessity standard for security-purpose facial recognition processing. |
| `US-MD-BALTIMORE` | Baltimore, MD | Baltimore Ord. 21-038 (expired) | 2022-12-31 | `default_on_ack` (public_facing / employee_only / consented_population) | None | None | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / 7d | Consented-population cameras only (US site + dual-control attestation + daily cap) | `pending_external_counsel` (monitor-only) | Pending external counsel confirmation that Baltimore Ord. 21-038 sunset (Dec 31, 2022) remains unrenewed and no successor local ordinance applies. |
| `US-NY` | New York | N.Y. law | 2020-03-21 | `default_on_ack` (public_facing / employee_only / consented_population) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice` | None | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / 7d | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline; NYC commercial and NY K-12 overlays enforce stricter local rules. |
| `US-NY-NYC` | New York City | NYC Admin. Code §22-1202 | 2021-07-09 | `default_on_ack` (public_facing / employee_only / consented_population) | `nyc_dcwp_sign` | None | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / Disabled | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline mapped to NYC Admin. Code §§22-1201–22-1205 and 6 RCNY §6-61. |
| `US-NY-K12` | New York K-12 school | NYSED 2023 determination | 2023-09-27 | `disabled_1n` (all audiences blocked) | None | None | employee: none; vip: none; visitor: none; watchlist: none | 365d / 0d / Disabled | Blocked (`disabled_1n`) | `pending_external_counsel` | Pending external counsel verification of NY State Tech. Law §106-b and NYSED Sept. 27, 2023 determination scope across private vs. public K-12 sites (conservatively blocked for all K-12). |
| `US-OR-PORTLAND` | Portland, OR | Portland City Code 34.10 | 2021-01-01 | `blocked_public_1n` (employee_only / consented_population) | None | None | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / 7d | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline mapped to Portland City Code Ch. 34.10 public-accommodation ban. |
| `US-CA` | California | CCPA/CPRA | 2023-01-01 | `default_on_ack` (public_facing / employee_only / consented_population) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice`, `ccpa_limit_spi_contact` | None | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / 7d | Consented-population cameras only (US site + dual-control attestation + daily cap) | `reviewed` | Internal statutory baseline mapped to CCPA/CPRA Cal. Civ. Code §§1798.100, 1798.121, 1798.140(ae). |
| `US-COMPREHENSIVE` | US comprehensive-privacy-law state | state comprehensive privacy law | 2023-01-01 | `default_on_ack` (public_facing / employee_only / consented_population) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice` | Required: `comprehensive_law_opt_in_consent` | employee: consent, employment, written_release; vip: consent, written_release; visitor: consent, written_release; watchlist: incident | 365d / 365d / 7d | Consented-population cameras only (US site + dual-control attestation + daily cap) | `pending_external_counsel` | Pending external counsel verification of state list, applicability thresholds, effective dates, and opt-in sensitive-data consent requirements across covered US states. |
| `GB` | United Kingdom | UK GDPR Art. 9 / DPA 2018 | 2018-05-25 | `consented_only` (`consented_population` only) | `entrance_sign`, `public_biometric_policy`, `employee_monitoring_notice`, `uk_privacy_information` | Required: `dpia_uploaded`, `appropriate_policy_document`; Incident: `substantial_public_interest` | employee: written_release; vip: written_release; visitor: written_release; watchlist: incident | 30d / 365d / Disabled | Blocked (US sites only) | `pending_external_counsel` | Pending external UK counsel verification of UK GDPR Art. 9, DPA 2018 Sch. 1 substantial public interest condition, DPIA/APD requirements, and 365-day product watchlist cap. |
| `EU` | EU/EEA | GDPR Art. 9 | 2018-05-25 | `disabled_1n` (all audiences blocked) | None | None | employee: none; vip: none; visitor: none; watchlist: none | 30d / 0d / Disabled | Blocked (`disabled_1n`) | `reviewed` | Internal statutory baseline; live 1:N disabled across all EU/EEA member states under GDPR Art. 9 / EU AI Act. |

## Pending External Counsel Sign-Off Checklist

The following rules are explicitly marked `pending_external_counsel` (`VERIFY_WITH_COUNSEL`) and have **not** been independently signed off by external counsel:

### `US-WA` — Washington (RCW 19.375 / MHMDA)

- **Counsel Review Status:** `pending_external_counsel`
- **Effective Date:** `2024-03-31`
- **Tier:** `consented_only`
- **Review Action Needed:** Pending external counsel verification of RCW 19.375 security exception interaction with Washington My Health My Data Act (RCW 19.373) biometric scope.
- **Rule Notes:** Incident basis allowed under the RCW 19.375 security exception, only with an MHMDA attestation (MHMDA treats biometric data as consumer health data and has no equivalent security carve-out for collection). verify with counsel
- **Statutory / Regulatory Citations:**
  - RCW 19.375 (Biometric identifiers) https://app.leg.wa.gov/RCW/default.aspx?cite=19.375
  - RCW 19.375.010(4), 19.375.020(7) (security purpose exception)
  - RCW 19.373 (My Health My Data Act) https://app.leg.wa.gov/RCW/default.aspx?cite=19.373

### `US-MD` — Maryland (MODPA)

- **Counsel Review Status:** `pending_external_counsel`
- **Effective Date:** `2025-10-01`
- **Tier:** `default_on_ack`
- **Review Action Needed:** Pending external counsel verification of MODPA §14-4607 strict-necessity standard for security-purpose facial recognition processing.
- **Rule Notes:** Restricted to the security purpose (owner attests). MODPA permits sensitive-data processing only where strictly necessary; consent cannot cure. verify with counsel
- **Statutory / Regulatory Citations:**
  - Md. Code, Com. Law §14-4601 et seq. (Maryland Online Data Privacy Act)
  - Md. Code, Com. Law §14-4607 (sensitive data only where strictly necessary)

### `US-MD-BALTIMORE` — Baltimore, MD (Baltimore Ord. 21-038 (expired))

- **Counsel Review Status:** `pending_external_counsel`
- **Effective Date:** `2022-12-31`
- **Tier:** `default_on_ack` (`monitor_only=True`)
- **Review Action Needed:** Pending external counsel confirmation that Baltimore Ord. 21-038 sunset (Dec 31, 2022) remains unrenewed and no successor local ordinance applies.
- **Rule Notes:** Monitor row: the private-sector ban expired on its sunset date and was not renewed. No added restriction; re-check before each rules release. verify with counsel
- **Statutory / Regulatory Citations:**
  - Baltimore City Council Bill 21-0001 / Ordinance 21-038 (private-sector facial recognition ban; sunset Dec 31, 2022)

### `US-NY-K12` — New York K-12 school (NYSED 2023 determination)

- **Counsel Review Status:** `pending_external_counsel`
- **Effective Date:** `2023-09-27`
- **Tier:** `disabled_1n`
- **Review Action Needed:** Pending external counsel verification of NY State Tech. Law §106-b and NYSED Sept. 27, 2023 determination scope across private vs. public K-12 sites (conservatively blocked for all K-12).
- **Rule Notes:** Schools may not purchase or use facial recognition technology. Blocked for every camera audience at a K-12 site. verify with counsel
- **Statutory / Regulatory Citations:**
  - N.Y. State Technology Law §106-b (biometric identifying technology in schools)
  - NYSED Commissioner's Determination on Biometric Identifying Technology in Schools (Sept. 27, 2023) https://www.nysed.gov/news/2023/state-education-department-issues-determination-biometric-identifying-technology-schools

### `US-COMPREHENSIVE` — US comprehensive-privacy-law state (state comprehensive privacy law)

- **Counsel Review Status:** `pending_external_counsel`
- **Effective Date:** `2023-01-01`
- **Tier:** `default_on_ack`
- **Review Action Needed:** Pending external counsel verification of state list, applicability thresholds, effective dates, and opt-in sensitive-data consent requirements across covered US states.
- **Rule Notes:** Biometric data is sensitive data: the owner attests that either the law's applicability threshold is not met or opt-in consent is obtained. Restricted to the security purpose. State list and effective dates vary. verify with counsel
- **Statutory / Regulatory Citations:**
  - Va. Code §59.1-575 et seq. (VCDPA)
  - Conn. Gen. Stat. §42-515 et seq. (CTDPA)
  - Utah Code §13-61-101 et seq. (UCPA)
  - Or. Rev. Stat. §646A.570 et seq. (OCPA)
  - IAPP US State Privacy Legislation Tracker https://iapp.org/resources/article/us-state-privacy-legislation-tracker/

### `GB` — United Kingdom (UK GDPR Art. 9 / DPA 2018)

- **Counsel Review Status:** `pending_external_counsel`
- **Effective Date:** `2018-05-25`
- **Tier:** `consented_only`
- **Review Action Needed:** Pending external UK counsel verification of UK GDPR Art. 9, DPA 2018 Sch. 1 substantial public interest condition, DPIA/APD requirements, and 365-day product watchlist cap.
- **Rule Notes:** Consented tier with DPIA upload and appropriate policy document. Incident basis only with a substantial-public-interest condition. Watchlist cap of 365 days is a product cap, not statutory. verify with counsel
- **Statutory / Regulatory Citations:**
  - UK GDPR Art. 9 (special category data)
  - Data Protection Act 2018 s.10 and Sch. 1 Part 2 para. 10 (preventing or detecting unlawful acts) https://www.legislation.gov.uk/ukpga/2018/12/schedule/1
  - Data Protection Act 2018 Sch. 1 Part 4 (appropriate policy document)
  - ICO, Biometric data guidance (2024) https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/lawful-basis/biometric-data-guidance-biometric-recognition/
