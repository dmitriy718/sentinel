# EdgeLab CI Launch & Sentinel Runway — Design Spec

Date: 2026-12-29
Status: Approved & Implemented (4 tailored variants; 3rd site: `nodeandbench.com` YouTube channel site, `benchandnode.com` optional redirect)

## 1. Intent & Why

Launch **EdgeLab CI** (dedicated real-hardware GitHub Actions runners for Edge AI — NVIDIA Jetson Orin Nano Super + optional Raspberry Pi 5 / AI HAT+ 2) as a waitlist-first beta pilot inside Sentinel's existing marketing site (`web/`). Use every EdgeLab CI touchpoint as a **runway for Sentinel**: Sentinel is dogfood showcase #1, putting the open-source CUDA Vision-AI platform directly in front of robotics, Vision-AI, and physical-security engineers.

## 2. Goals, Non-Goals & Anti-Goals

- **Goals:**
  - Ship a conversion-ready `/edgelab` landing page inside `web/` reusing existing design tokens, `SEO`, `Layout`, Tailwind, Framer Motion, and `/api/contact` lead capture (zero new backend API endpoints).
  - Support a dedicated subdomain entry URL (`https://edgelab.horizonsvc.com`) and clean cross-site funnel attribution (`?ref=horizonsvc|novahorizon|nodeandbench|sentinel`) mapped into `/api/contact`'s `source` field, with tailored SPA views per attached site.
  - Anchor pricing to verified late-2026 retail hardware costs (Orin Nano Super `\$399`, Pi 5 8 GB `~\$175–190`, Pi 5 16 GB `\$385`, AI HAT+ 2 `\$200`), pre-selling founding pilot slots before buying extra hardware.
  - Reuse Sentinel's existing `launch_kit.md` copy with coordinated EdgeLab CI + Sentinel posts for NVIDIA Jetson Forums, `r/ROS`, `r/computervision`, and HN.
- **Non-Goals (Phase 1):**
  - No automated billing/Stripe checkout webhook yet (pilot reservations are captured via `/api/contact`, invoiced manually once a board is confirmed online).
  - No bare-metal automated provisioning scripts in this phase (`Orin Nano Super` 2 TB NVMe A/B + `EBP15` VLAN/MediaMTX scripts follow after the page ships / first pilot commits).
  - No changes to `sentinel/api/marketing_leads.py` or live production servers (`novahorizon-prod`, `homeserv`).
- **Anti-Goals:**
  - No fake testimonials, fake logos, invented SLAs, or residential-ISP uptime guarantees disguised as datacenter SLAs.
  - No shared anonymous public-fork PR execution on bare-metal hardware.
  - No access to live home cameras — RTSP replay uses pre-recorded synthetic/stock/customer-uploaded `.mp4` clips only on an isolated VLAN.

## 3. Constraints

- Must pass `web/` checks (`npm run lint`, `npm test`, `npm run build` including `generate-sitemap.ts`, `npm audit --audit-level=high`).
- Canonical SEO URL stays `https://horizonsvc.com/edgelab` so the dedicated subdomain never splits search equity.
- Do not leak Cloudflare origin IPs or secrets in repo templates (use placeholder/domain names only).
- Existing `web/` lead capture (`ContactInquiryRequest` in `sentinel/api/marketing_leads.py`) has `extra="forbid"` and allows `name`, `email`, `message`, `organization`, `company`, `phone`, `inquiry_type`, `subject`, `consent_contact`, and `source` (`<=64` chars).

## 4. Approaches Considered

1. **Waitlist-First Dual Launch inside `web/` (Chosen):** Fast `/edgelab` route in Sentinel's existing React SPA + existing `/api/contact` backend + cross-links from `horizonsvc.com`, `novahorizon.net`, and a 3rd site + subdomain entry (`edgelab.horizonsvc.com`). Fastest validation (`~1–2 days`), zero new repo/backend. Trade-off: pilots 1–3 are onboarded manually.
2. **Hardware-First Automation:** Build full NVMe A/B provisioning, `EBP15` VLAN/MediaMTX stack, and PDU reset scripts before launching the page. Trade-off: slower market signal before knowing whether buyers prefer Orin Nano Super, Orin NX, or an Engine Farm.
3. **Multi-Target Engine Farm First:** Sell `.onnx` → `.engine`/`.hef` compilation API upfront instead of dedicated runners. Trade-off: stronger moat long-term, higher upfront engineering before first revenue.

## 5. Design Details

### 5.1 Route & Information Architecture (`web/src/pages/EdgeLab.tsx`)
- Route: `/edgelab` added to `web/src/App.tsx`, `web/scripts/generate-sitemap.ts` (priority `0.9`, `weekly`), and discreet links in `Nav.tsx` (or `Solutions`/`Resources`) + `Footer.tsx`.
- Sections:
  1. **Hero:** *"Dedicated Real-Hardware GitHub Actions Runners for Edge AI"* + dual CTAs (*Reserve a Pilot Slot* → `#pilot-form`, *See Sentinel Dogfood* → `/platform` + GitHub repo).
  2. **Honest Problem / Proof:** Why cloud CI fails on CUDA/TensorRT/Hailo-10H, paired with **real verified Sentinel metrics** (e.g., `homeserv` RTX 5060 `real_model` CUDA gate: `6 passed`, `torch 2.14.1+cu130`, `14.62s`, `Sentinel 4.5.0`).
  3. **Hardware Lineup & Late-2026 Beta Pricing Cards:**
     - **Jetson Orin Nano Super (JetPack 6.1, 2 TB NVMe, CUDA/TensorRT)** — **\$149–\$199/mo** (beta pilot)
     - **Raspberry Pi 5 8 GB + AI HAT+ 2 (Hailo-10H, 40 TOPS INT4, 8 GB NPU RAM)** — **\$99–\$129/mo** (beta pilot)
     - **Raspberry Pi 5 16 GB + AI HAT+ 2 (Hailo-10H + 16 GB host RAM)** — **\$149–\$179/mo** (beta pilot)
     - **Dual-Vendor Bundle (Orin Nano Super + RPi 5 / AI HAT+ 2)** — **\$229–\$269/mo**
     - Note: *Billing starts only after your dedicated board is provisioned and verified. Founding pilot slots limited; cancel anytime.*
  4. **Security & Isolation Guarantee:** Dedicated physical board (private repos only, zero anonymous public forks), per-tenant isolated VLAN (outbound HTTPS 443 to GitHub only), **zero live cameras** (pre-recorded synthetic/stock/customer-uploaded `.mp4` replay via MediaMTX), LUKS cryptographic wipe + golden rootfs rollback on cancellation.
  5. **Dogfood Showcase (Sentinel Runway):** Brief section linking directly to Sentinel (`/platform`, `/pricing`, `/demo`, `https://github.com/dmitriy718/sentinel`) explaining that Sentinel's own releases run on the exact same harness.
  6. **Pilot Reservation Form (`EdgeLabPilotForm`):** Submits to existing `POST /api/contact` with:
     - `inquiry_type: "edgelab_pilot"`
     - `subject: "EdgeLab CI Pilot — <selected SKU>"`
     - `source`: sanitized `?ref=` query param (fallback `"edgelab_direct"`, allowlisted / truncated to `<=64` chars)
     - Standard fields: `name`, `email`, `organization`, `sku` (serialized cleanly into `subject`/`message`), optional repo/workload `message`, required `consent_contact` checkbox.
     - Reuses existing `postMarketingForm`, `validateField`, `formatApiError`, and `trackEvent`.
  7. **FAQ:** Live camera privacy, dedicated vs. shared, ISP/beta disclaimer, why AI HAT+ 2 uses 8 GB Pi for scale, cancellation wipe.

### 5.2 Subdomain & Cross-Site Funnel Artifacts (`deploy/vps-marketing/`)
- Provide copy-paste **Caddy snippet** for `edgelab.horizonsvc.com` (301 redirect to `https://horizonsvc.com/edgelab?ref=edgelab_sub` — **recommended** so SEO & cookies/CORS for `/api/contact` work seamlessly with zero extra config) — plus an optional SPA-proxy variant if a standalone URL bar is strongly preferred.
- Provide lightweight **drop-in promo banner/card HTML snippets** (with UTM / `?ref=` links) for `horizonsvc.com`, `novahorizon.net`, and `nodeandbench.com` (YouTube channel primary site; `lab.nodeandbench.com` shortcut + optional `benchandnode.com` → `nodeandbench.com` consolidation redirect).
- Add a reusable **Sentinel README dogfood badge block** (kept in the launch kit until the Orin runner is live — don't claim Orin CI before the board runs!).

### 5.3 Testing
- Add `web/src/__tests__/EdgeLab.test.tsx`: renders pricing/isolation/Sentinel runway, verifies canonical SEO tag, validates required fields + consent, submits `POST /api/contact` with `inquiry_type: "edgelab_pilot"` and `?ref=novahorizon` mapped to `source`, handles API error cleanly.
- Run `npm run lint`, `npm test`, `npm run build` inside `web/`.

## 6. Calls Made by Builder (Review While Reading)

- **`inquiry_type: "edgelab_pilot"` on `/api/contact`:** Reuses the existing hardened lead-capture endpoint with zero backend changes (`marketing_leads.py` accepts strings up to 64 chars).
- **301 redirect for `edgelab.horizonsvc.com` → `https://horizonsvc.com/edgelab?ref=edgelab_sub`:** Avoids split SEO canonicals and cross-origin API issues with `/api/contact`.
- **No README badge edit yet:** Wait until the Orin Nano Super actually passes a CI run so Sentinel's public README stays 100% honest.

## 7. Resolved Owner Decisions

1. **Third site domain:** **`nodeandbench.com`** (primary YouTube channel site; `lab.nodeandbench.com` redirects into the `nodeandbench` view, and `benchandnode.com` stays ready to consolidate via 301 redirect).
2. **Subdomain behavior:** `301` redirect `edgelab.horizonsvc.com` → `https://horizonsvc.com/edgelab?ref=edgelab_sub` (approved).
3. **Nav placement:** Top-level `EdgeLab` link in `web/src/components/layout/Nav.tsx` + Footer + `Resources` / `Home` cross-links (approved).
