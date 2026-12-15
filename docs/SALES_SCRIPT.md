# Sentinel 3.0 by Horizon — Live Demonstration Guide

## Opening

“Sentinel 3.0 brings 100% on-premises GPU camera intelligence, welfare assistance, and tamper-evident footage governance to your existing cameras—with zero cloud video-streaming fees. Let’s connect a live camera right now so you can evaluate setup, the AI Vision Live HUD, the Live Model Trace, and dual-owner evidence protection firsthand.”

---

## Discovery questions

Ask before configuring the demo workflow:

1. Which physical events, safety checks, or operational rules warrant immediate staff attention versus quiet timeline review?
2. Which IP, ONVIF, or USB cameras, resolutions, and LAN or Tailscale paths are currently in place?
3. How many business owners or administrators oversee security footage, and who should hold dual-owner approval authority?
4. What retention window and internet-outage operating behavior does your site require?
5. Are doorway foot-traffic counts, queue monitoring, parking occupancy, or welfare checks valuable alongside security alerts?
6. Which jurisdiction, workplace-notice, DPIA, or biometric-consent policies govern your sites and camera views?

---

## Live demonstration flow

1. **On-prem GPU sovereignty** — Open Readiness Center / System Info to show the exact local NVIDIA GPU, driver or JetPack version, host-bound license ID, and provisioned offline models running locally without cloud video uploads.
2. **First-Run Camera Wizard & Camera Bridge** — Add a direct IP camera, local USB webcam, or a remote USB camera shared from another workstation via `camera_bridge.py`.
3. **AI Vision Live HUD & Live Model Trace** — Open Live View to show smooth source-rate video decoupled from inference cadence, switch between `Guard` and `Analyst` HUD modes, and hover items in the side-by-side **Live Model Trace** to show transparent, metadata-only pipeline steps.
4. **Camera Profiles & Zones** — Apply one of the 11 profile templates (for example, Foot Traffic, Restricted Area, or Queue Monitor) and show sub-second live zone hot-reload.
5. **Early Warning Physical Events & Welfare Checks** — Walk through observable kinematic patterns (such as a **Person down — welfare check** card, close-proximity rapid approach, or sudden contact impulse), highlighting editable site SOP playbooks, exclusion zones, shadow-mode commissioning, and complete isolation from personal identity.
6. **Consent-Gated Face Recognition & People Directory** *(only when applicable to buyer jurisdiction and use case)* — Show the fail-closed compliance gate (confirming public-facing and closed-gate cameras emit zero face crops), the encrypted People directory, Signed Release Roster, and qualitative similarity bands (`Strong`, `Possible`, `Weak`) with human verification.
7. **Tamper-Proof Dual-Owner Footage Integrity** — Show a Merkle-sealed evidence clip and attempt a retention reduction or coverage deletion on a two-owner tenant to demonstrate the `pending_approval` dual-owner safeguard and 7-day cooling delay.
8. **Commissioning & Sizing** — Review live GPU memory, disk headroom, and thermal telemetry to explain how final appliance sizing is measured for the site.

---

## Required framing & disclosures

- **Human-in-the-loop assistance**: Sentinel assists trained staff review; no automated camera system is guaranteed to detect every physical event or match every person, and *no action is taken against an individual on an alert alone*.
- **Observable kinematics only**: Early Warning evaluates observable body-pose and trajectory kinematics in a scene window—never emotions, motives, or internal states—and ships with uncalibrated priors that can be calibrated per site after structured owner/admin feedback.
- **Environment dependence**: Throughput and detection quality depend on the exact GPU SKU, model, camera optics, mounting angle, frame rate, lighting, occlusion, and ambient thermal conditions.
- **Truthful data-egress boundary**: All video inference runs locally on the site GPU; only buyer-configured notification channels, archive targets, or support bundles transmit specified outbound data.
- **Compliance-first gating**: Optional facial recognition and jurisdictional physical-event patterns are demonstrated and enabled only where site jurisdiction, notice, DPIA, and consent requirements are satisfied.
- **Risk reduction, not legal certification**: Dual-owner controls, read-only API media mounts, encryption at rest, and Merkle hash chains strengthen evidence integrity and governance; they are not a substitute for independent legal counsel or regulatory certification.

---

## Strict rules — never say or claim

- **Zero invented or unverified metrics**: Never quote unmeasured accuracy rates, percentage scores, false-alarm guarantees, Early Warning lead-time numbers, universal FPS figures, boot times, or ROI calculations.
- **Zero emotion or motive claims**: Never claim Sentinel reads emotions, motives, character, or what a person is about to decide, and never use sensationalized crime-prediction or hype terminology when describing Early Warning physical events.
- **Zero "auto-learning" myths**: Never claim that clicking feedback automatically retrains neural weights in the background; explain truthfully that neural models are pinned offline and site calibration requires explicit owner approval once minimum labeled event counts are met.
- **Zero blanket compatibility claims**: Never claim "works with every camera" or "zero internet ever" when the buyer's workflow includes email, Telegram, SMS, WhatsApp, or remote alerting.
- **Zero unverified commercial terms**: Never quote competitor pricing without current public sources, and never promise trial periods, warranties, or response SLAs outside the buyer's written Horizon proposal.

---

## Close

“If this on-premises workflow matches your operational and governance goals, our next step is a structured site commissioning test—often starting in non-disruptive shadow mode—with your target camera mix. We will measure real GPU utilization, validate camera placement and retention needs, review your jurisdiction and dual-owner setup, and deliver a transparent sizing and capability proposal based on observed site results.”
