# Web Marketing Necessities — What You Need Before Launch

This document lists every external service, API key, tracking code, and tool you need to acquire before launching paid marketing for Sentinel AI. Each item includes **why** you need it, **where** to get it, **how** to set it up (step-by-step), and **current pricing** as of March 2026.

---

## 1. Google Tag Manager (GTM)

**Why:** GTM is a single container that manages ALL your tracking tags (GA4, Google Ads, LinkedIn, Meta, Clarity) from one interface. Without it, every tracking change requires a code deployment. With GTM, you manage tags from a web UI with version control and preview/debug mode.

**What you'll receive:** A Container ID in the format `GTM-XXXXXXX`

**Pricing:** Free. No limits on containers, tags, or traffic.

**Where:** [tagmanager.google.com](https://tagmanager.google.com)

**How to acquire:**
1. Go to [tagmanager.google.com](https://tagmanager.google.com)
2. Sign in with the Google account you want to manage marketing from (ideally a shared company account, e.g., marketing@horizonsvc.com)
3. Click **"Create Account"**
4. Enter account name: `Horizon Services`
5. Enter container name: `horizonsvc.com`
6. Select platform: **Web**
7. Click **"Create"** and accept the Terms of Service
8. You'll see two code snippets — copy both:
   - Snippet 1 goes in the `<head>` of every page
   - Snippet 2 goes immediately after the opening `<body>` tag
9. Your Container ID (`GTM-XXXXXXX`) is shown at the top of the dashboard
10. Note: In our implementation, we load GTM dynamically based on cookie consent, so you just need to provide the Container ID

**Critical note:** If you use GTM to deploy GA4, do NOT also hardcode the GA4 gtag.js snippet — this causes double-counting.

---

## 2. Google Analytics 4 (GA4)

**Why:** GA4 is the core analytics platform. It tracks page views, user engagement, scroll depth, outbound clicks, file downloads, and custom conversion events (demo requests, contact form submissions). Without GA4, you cannot measure which marketing channels drive leads.

**What you'll receive:** A Measurement ID in the format `G-XXXXXXXXXX`

**Pricing:** Free. No traffic limits for the standard version. (GA4 360 exists for enterprises at custom pricing — you do not need this.)

**Where:** [analytics.google.com](https://analytics.google.com)

**How to acquire:**
1. Go to [analytics.google.com](https://analytics.google.com)
2. Click **"Start measuring"** (or the gear icon > **"Create Property"** if you already have an account)
3. **Account setup:** Enter account name `Horizon Services`, configure data sharing settings (recommend enabling all for better insights)
4. **Property setup:** Enter property name `Sentinel AI Marketing Site`, select your reporting time zone (Eastern Time), select currency (USD)
5. **Business details:** Select industry category `Technology`, business size `Small`
6. **Business objectives:** Select `Generate leads`, `Raise brand awareness`
7. Click **"Create"**
8. Choose platform: **Web**
9. Enter website URL: `horizonsvc.com`, stream name: `Sentinel Marketing`
10. Leave **Enhanced Measurement** ON (this auto-tracks scrolls, outbound clicks, site search, video engagement, file downloads)
11. Click **"Create Stream"**
12. Your **Measurement ID** (`G-XXXXXXXXXX`) is displayed on the stream details page
13. Click **"View Tag Instructions"** > **"Install manually"** to see the gtag.js code (but we'll deploy via GTM instead)

**After setup — configure Key Events (conversions):**
1. In GA4, go to **Admin** > **Events**
2. You'll see auto-collected events. Click **"Create Event"** to add custom ones:
   - `demo_request_submitted` — fires when demo form is submitted
   - `contact_form_submitted` — fires when contact form is submitted
   - `pricing_click` — fires when user clicks a pricing CTA
3. For each custom event, toggle **"Mark as key event"** to track it as a conversion

---

## 3. Google Search Console (GSC)

**Why:** GSC shows you how Google sees your site — which keywords you rank for, which pages are indexed, Core Web Vitals scores, mobile usability issues, and crawl errors. Essential for SEO monitoring.

**What you'll receive:** Verification of site ownership (no separate key needed)

**Pricing:** Free.

**Where:** [search.google.com/search-console](https://search.google.com/search-console)

**How to acquire:**
1. Go to [search.google.com/search-console](https://search.google.com/search-console)
2. Click **"Add Property"**
3. Choose **"URL prefix"** method (simpler) and enter `https://horizonsvc.com`
4. **Verify ownership** — choose one method:
   - **HTML file upload** (recommended): Download the verification HTML file, upload it to the root of your web server (`/var/www/horizonsvc.com/html/`)
   - **HTML meta tag**: Add a `<meta name="google-site-verification" content="...">` tag to `index.html`
   - **DNS record**: Add a TXT record to your domain's DNS settings
   - **Google Analytics**: If GA4 is already installed, GSC can auto-verify via that
5. Click **"Verify"**
6. After verification, go to **Sitemaps** in the left sidebar
7. Enter `sitemap.xml` and click **Submit** (our implementation will auto-generate this)

**After setup — key actions:**
- Check the **Performance** tab weekly for keyword rankings and click-through rates
- Review **Page Indexing** to ensure all pages are being crawled
- Monitor **Core Web Vitals** for performance issues
- Set up email alerts for critical issues

---

## 4. Microsoft Clarity

**Why:** Clarity provides free, unlimited session recordings and heatmaps. You can watch exactly how users interact with your pricing page, where they get stuck on forms, what they click on, and where they drop off. The AI Copilot feature summarizes patterns across hundreds of recordings automatically.

**What you'll receive:** A Clarity Project ID (numeric string)

**Pricing:** Completely free. Forever. No traffic caps, no session limits, no paid tier. No credit card required.

**Where:** [clarity.microsoft.com](https://clarity.microsoft.com)

**How to acquire:**
1. Go to [clarity.microsoft.com](https://clarity.microsoft.com)
2. Click **"Sign up"** — use a Microsoft, Google, or Facebook account
3. Click **"Add new project"**
4. Enter project name: `Sentinel AI Marketing`
5. Enter website URL: `https://horizonsvc.com`
6. Select category: **Technology**
7. Click **"Create"**
8. Go to **Settings** > **Setup** > **Install tracking code manually**
9. Copy the **Clarity Project ID** from the script (it's the string in `clarity("set", "PROJECT_ID", ...)`)
10. Data starts flowing within minutes of installation

**Limitations to be aware of:** 30-day data retention. No A/B testing built in. Some delay in data processing (not real-time).

**Integrations:** Clarity integrates directly with GA4 — you can see Clarity recordings linked to GA4 sessions. Enable this in Clarity Settings > Integrations.

---

## 5. LinkedIn Insight Tag

**Why:** 80% of B2B social media leads come from LinkedIn. The Insight Tag enables: (1) Conversion tracking for LinkedIn Ads, (2) Website Demographics — see your visitors' job titles, companies, and industries even without running ads, (3) Retargeting — build audiences of people who visited your pricing or demo pages.

**What you'll receive:** A LinkedIn Partner ID (numeric) and a JavaScript snippet

**Pricing:** Free (part of LinkedIn Campaign Manager). You need a LinkedIn account but do NOT need to run ads to use the Insight Tag.

**Where:** [linkedin.com/campaignmanager](https://www.linkedin.com/campaignmanager/)

**How to acquire:**
1. Go to [linkedin.com/campaignmanager](https://www.linkedin.com/campaignmanager/)
2. If prompted, create an ad account (you do NOT need to fund it or create campaigns)
3. Enter business name: `Horizon Services`, currency: USD, LinkedIn Page: link your company page
4. In Campaign Manager, click **Analyze** > **Insight Tag** in the left navigation
5. Click **"Install my Insight Tag"**
6. Choose **"I will install the tag myself"**
7. Copy the JavaScript snippet — it contains your Partner ID
8. The Partner ID is the numeric value in the `_linkedin_partner_id` variable
9. After installation, wait up to 24 hours for verification — a LinkedIn member must visit your site for it to show "Active"

**After setup:**
- Go to **Analyze** > **Website Demographics** to see who's visiting (available after ~300 visits)
- Set up **Conversion Actions**: Analyze > Conversions > Create Conversion > URL-based or event-based
- Create **Matched Audiences**: Plan > Audiences > Create > Website for retargeting

---

## 6. Meta (Facebook) Pixel + Conversions API

**Why:** Even though you're B2B, Meta's CPMs are 50-70% cheaper than LinkedIn. Your prospects use Facebook/Instagram outside work hours. The "search-to-social" strategy captures high-intent traffic via Google Ads, then retargets those visitors on Meta at dramatically lower cost. Meta consistently delivers 60% lower cost-per-lead than Google Ads in many B2B benchmarks.

**What you'll receive:** A Pixel ID (numeric string, ~16 digits)

**Pricing:** Free.

**Where:** [business.facebook.com/events_manager](https://business.facebook.com/events_manager)

**How to acquire:**
1. Go to [business.facebook.com](https://business.facebook.com) and create a Business Manager account if you don't have one
2. Navigate to **Events Manager** (left sidebar or direct link above)
3. Click **"Connect Data Sources"** > **"Web"**
4. Name your pixel: `Sentinel AI Marketing`
5. Enter website URL: `https://horizonsvc.com`
6. Click **"Create Pixel"**
7. Choose **"Install code manually"**
8. Copy the base pixel code — the Pixel ID is the number in `fbq('init', 'YOUR_PIXEL_ID')`
9. Add standard events for B2B:
   - `Lead` — fire on demo/contact form submission
   - `ViewContent` — fire on pricing page view
   - `CompleteRegistration` — fire on account signup

**Conversions API (CAPI) — strongly recommended:**
Browser-side tracking alone now misses 50%+ of conversions due to iOS privacy restrictions and ad blockers. CAPI sends events server-side, recovering up to 15% of lost signal.
1. In Events Manager, go to **Settings** for your pixel
2. Scroll to **Conversions API**
3. Generate an **Access Token** — save this securely
4. The CAPI requires server-side implementation (send events from your backend via HTTP POST to Meta's API)
5. For now, just save the Access Token — we can implement CAPI in a later phase

---

## 7. Google Ads Conversion Tracking

**Why:** If you run Google Ads, conversion tracking tells Google's algorithm which clicks lead to leads. Without it, Smart Bidding optimizes for clicks (cheap but useless) instead of conversions (expensive but valuable). Enhanced Conversions recovers 5-15% more measured conversions as browsers block third-party cookies.

**What you'll receive:** A Conversion ID (format: `AW-XXXXXXXXX`) and Conversion Label (per action)

**Pricing:** Free (part of Google Ads account). You only pay for ads, not tracking.

**Where:** [ads.google.com](https://ads.google.com)

**How to acquire:**
1. Go to [ads.google.com](https://ads.google.com) and sign in (or create an account)
2. Click the **Tools icon** (wrench) > **Measurement** > **Conversions**
3. Click **"+ New conversion action"** > **"Website"**
4. Enter your domain: `horizonsvc.com`, click **"Scan"**
5. Click **"Add a conversion action manually"**
6. Configure:
   - Name: `Demo Request Submitted`
   - Category: `Submit lead form`
   - Value: Don't use a value (or set a static value if you know your average deal size)
   - Count: `One` (count one conversion per click, appropriate for leads)
   - Click-through window: `30 days` (B2B has longer consideration cycles)
   - View-through window: `1 day`
7. Click **"Done"** then **"Save and continue"**
8. Choose **"Use Google Tag Manager"** as the setup method
9. Copy your **Conversion ID** and **Conversion Label**
10. Repeat for each conversion action (contact form, pricing click, etc.)

**Enhanced Conversions (do this after basic setup):**
1. In Google Ads: Tools > Conversions > Settings
2. Turn on **Enhanced Conversions**
3. Choose the Web setup method
4. This hashes first-party data (email, phone) and sends it to Google to improve measurement accuracy

---

## 8. PostHog (A/B Testing & Product Analytics)

**Why:** PostHog replaces the sunset Google Optimize with a modern A/B testing platform. It also provides feature flags, session replay, and product analytics in one tool. The free tier is generous enough for a B2B marketing site.

**What you'll receive:** An API Key (project-level) and a Host URL

**Pricing:** Free tier: 1M events/month, 5K session recordings/month. Paid: usage-based starting ~$150/month.

**Where:** [posthog.com](https://posthog.com)

**How to acquire:**
1. Go to [posthog.com](https://posthog.com) and click **"Get started - free"**
2. Sign up with email or Google/GitHub
3. Create an organization: `Horizon Services`
4. Create a project: `Sentinel Marketing`
5. Choose **Cloud** (US or EU hosting) — recommended over self-hosted for full functionality
6. On the setup page, you'll see:
   - **API Key** (format: `phc_XXXXXXXXXXXXXXXX`)
   - **Host URL** (e.g., `https://us.i.posthog.com` or `https://eu.i.posthog.com`)
7. Copy both values
8. PostHog provides a JavaScript snippet for installation, but we'll integrate it via our analytics abstraction layer

**After setup — creating A/B tests:**
1. Go to **Experiments** in the left sidebar
2. Click **"New experiment"**
3. Define variants (A, B, C), set traffic allocation
4. Define your key metric (e.g., `demo_request_submitted` event)
5. PostHog handles variant assignment, statistical significance calculation, and results visualization

**Note:** PostHog can serve as a standalone A/B testing engine OR complement our custom admin dashboard. If you prefer to use PostHog's built-in UI, you can skip building a custom dashboard.

---

## 9. Cookie Consent CMP (CookieYes)

**Why:** GDPR and ePrivacy regulations require that you block ALL analytics and marketing cookies until users actively opt in. Fines can reach 20 million EUR or 4% of global annual turnover. A Consent Management Platform (CMP) handles this automatically and integrates with Google Consent Mode v2 (mandatory for EU audiences).

**What you'll receive:** A CookieYes Site ID and a JavaScript snippet

**Pricing:** Free for up to 100 pages. Paid plans start at $12/month for unlimited pages.

**Where:** [cookieyes.com](https://www.cookieyes.com)

**How to acquire:**
1. Go to [cookieyes.com](https://www.cookieyes.com) and click **"Sign Up Free"**
2. Create an account with your email
3. Add your website: `https://horizonsvc.com`
4. CookieYes will scan your site and categorize detected cookies
5. Customize the banner appearance to match your brand (colors, text, button styles)
6. Set default consent state:
   - For US visitors: can default to "accept" (no GDPR requirement, though CCPA applies in California)
   - For EU/EEA visitors: must default to "deny" with opt-in required
7. Enable **Google Consent Mode v2** integration in Settings
8. Copy the installation script — it contains your Site ID
9. The script goes in the `<head>` before any other tracking scripts

**Note:** We already have a custom CookieBanner component. You have two options:
- **Option A:** Replace our custom banner with CookieYes (handles compliance automatically, recommended for legal coverage)
- **Option B:** Keep our custom banner but wire it up to block/unblock tracking scripts based on consent (requires more manual work but keeps the current design)

---

## 10. UTM Parameter Naming Convention

**Why:** UTM parameters are how you attribute leads to specific campaigns, channels, and ad creatives. Without a consistent naming convention, your GA4 data becomes a mess of `utm_source=LinkedIn` vs `utm_source=linkedin` vs `utm_source=li` — each appearing as separate sources.

**What you'll receive:** A naming convention document (internal, no external service needed)

**Pricing:** Free.

**How to set up:**
1. Use Google's free [Campaign URL Builder](https://ga-dev-tools.google/ga4/campaign-url-builder/) to generate tagged URLs
2. Establish these conventions:
   - Always lowercase: `linkedin` not `LinkedIn`
   - Use hyphens as separators: `spring-campaign` not `spring_campaign` or `springCampaign`
   - Include date codes: `sentinel-demo-2026q1`
   - Standard source names: `google`, `linkedin`, `meta`, `email`, `direct`
   - Standard medium names: `cpc` (paid search), `social` (organic social), `paid-social` (paid social), `email`, `referral`
3. Never use UTMs on internal links (this causes false session starts in GA4)
4. Create a shared spreadsheet tracking all active campaign URLs

**Example UTM-tagged URL:**
```
https://horizonsvc.com/demo?utm_source=linkedin&utm_medium=paid-social&utm_campaign=sentinel-demo-2026q1&utm_content=video-testimonial-v2
```

---

## 11. Structured Data / JSON-LD

**Why:** Structured data helps Google understand your site's content and can generate rich snippets in search results (star ratings, FAQ dropdowns, pricing info). This improves click-through rates by 20-30% without changing your ranking position.

**What you'll receive:** Nothing external — this is code you add to your site

**Pricing:** Free.

**How to implement:**
1. We will add JSON-LD scripts to relevant pages:
   - **Organization** schema: company name, logo, contact info, social profiles
   - **Product** schema: Sentinel AI product details, pricing, features
   - **FAQPage** schema: pricing FAQ questions and answers (creates expandable FAQ snippets in Google)
   - **BreadcrumbList** schema: site navigation hierarchy
2. Validate using Google's [Rich Results Test](https://search.google.com/test/rich-results)
3. Monitor in Google Search Console under **Enhancements**

**Note:** This is implemented in code — no external service or key needed. Included here because it requires understanding of schema.org markup.

---

## 12. XML Sitemap

**Why:** A sitemap tells search engines about all the pages on your site and when they were last updated. Without it, Google may not discover or re-crawl all your pages efficiently. Your current `robots.txt` already references `/sitemap.xml` but the file doesn't exist yet.

**What you'll receive:** Nothing external — this is generated at build time

**Pricing:** Free.

**How to implement:**
1. We will add a Vite plugin or post-build script that generates `sitemap.xml`
2. The sitemap will list all public routes with `<lastmod>` dates
3. Google ignores `<priority>` and `<changefreq>` — only `<lastmod>` matters
4. After deployment, submit the sitemap URL in Google Search Console (see item #3)

**Note:** Like structured data, this is code — no external account needed. Listed here because it requires the sitemap to be submitted to GSC.

---

## Summary Checklist

| # | Item | Type | Cost | Priority | Status |
|---|------|------|------|----------|--------|
| 1 | Google Tag Manager | Container ID | Free | Critical | [ ] |
| 2 | Google Analytics 4 | Measurement ID | Free | Critical | [ ] |
| 3 | Google Search Console | Site verification | Free | Critical | [ ] |
| 4 | Microsoft Clarity | Project ID | Free | Critical | [ ] |
| 5 | LinkedIn Insight Tag | Partner ID | Free | Critical (B2B) | [ ] |
| 6 | Meta Pixel | Pixel ID | Free | High | [ ] |
| 7 | Google Ads Conversions | Conversion ID + Labels | Free | When running ads | [ ] |
| 8 | PostHog | API Key + Host URL | Free tier | High | [ ] |
| 9 | CookieYes CMP | Site ID | $12/mo | High (legal) | [ ] |
| 10 | UTM Convention | Internal doc | Free | Critical | [ ] |
| 11 | Structured Data | Code only | Free | High (SEO) | [ ] |
| 12 | XML Sitemap | Code only | Free | High (SEO) | [ ] |

**Action items for you (the human):**
1. Create accounts for items 1-9 using the steps above
2. Provide the IDs/keys to me so I can wire them into the codebase
3. Items 10-12 require no accounts — I'll implement them directly

**Time estimate:** Creating all accounts takes approximately 1-2 hours. Most are just "sign up and copy the ID."
