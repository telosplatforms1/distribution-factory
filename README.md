# Campaign MCP

Campaign MCP is a local MCP server that helps you grow an app with paid
acquisition. Connect it to Claude Code, Codex or another MCP client, sign in
to your ad accounts with your own developer apps, and ask the agent to:

- report spend and performance across Google, Meta, Reddit, LinkedIn, X, TikTok,
  Microsoft Advertising and Apple Ads
- plan budgets and compare campaigns by cost per signup and projected ROI
- change daily budgets, pause or resume campaigns after you approve each change
- tie ad results to product usage with read-only GA4 and PostHog analytics
- prepare ads, review them, and create them **paused** after you approve them
- build landing pages from your brand's `DESIGN.md`
- track research topics on X, Reddit and the news

Campaign MCP does not send messages, emails or DMs. Ads are always created
paused, and every write needs your approval in a local terminal prompt.
Everything runs on your machine with your own provider apps and accounts.
No intermediary sign-in or hosting service is involved unless you install an
extension that adds one.

## What works today and what's missing

| Area | Works today | Missing |
| --- | --- | --- |
| Ad reporting | Google, Reddit and LinkedIn inventory and performance reports, plus one cross-platform `ads_summary`. X through X's Ads MCP. Meta through Meta's official MCP. | X and Meta are not in `ads_summary`. No TikTok, Apple Search Ads or Microsoft Ads. |
| Spend | Set a daily budget, pause or resume on Google, LinkedIn and Reddit, each approved in your terminal. | No spend changes on X or Meta from Campaign MCP. No automatic budget rules or caps. |
| Making ads | Paused Google Responsive Display ads, LinkedIn Single Image ads and copies of existing Reddit ads, from a shared preview you approve. | No Google Search or Performance Max ads, no new Reddit ads from new creative, no video ads. LinkedIn is limited to the US and Canada in English. Image generation comes from your MCP client's own tools. |
| Analysis | Cost per signup, CAC and projected ROI in the demo. Read-only GA4 reports and PostHog trends and HogQL queries. | No Stripe or revenue data, no app store data, no attribution joining ad clicks to signups automatically. |
| Landing pages | Brand `DESIGN.md` library, saved example pages, and the Impeccable skill for building pages. | No built-in hosting. Publishing uses your own site's deploy. |
| Research | Saved topics with scheduled searches on X (Grok) and Reddit and the news (Perplexity), using your own keys. | No other sources, such as Hacker News or app reviews. |
| Setup | `campaign-mcp doctor`, `campaign-mcp demo` with fictional data, and your own developer app on every platform. | No package on PyPI yet, so installs come from a git checkout. |
| Outreach | Not in scope by design. See [No outreach](#no-outreach). | Nothing planned. |

## Set up in 10 minutes

You need Python 3.11+, [uv](https://docs.astral.sh/uv/) and git. Ten minutes
gets you a working install, the demo, and a check of every connection.
Connecting a live ad account depends on each platform's developer app, and
some platforms review new apps before they work (see the table in step 5).

### 1. Install (2 minutes)

```sh
git clone https://github.com/telosplatforms1/distribution-factory.git
cd distribution-factory
uv sync --extra google
```

### 2. Add it to your MCP client (1 minute)

Use the absolute path to your checkout.

```sh
claude mcp add --transport stdio campaign-mcp -- uv --directory "$PWD" run campaign-mcp serve
codex mcp add campaign-mcp -- uv --directory "$PWD" run campaign-mcp serve
```

### 3. Try the demo (2 minutes, no accounts needed)

Ask your agent **"Start a demo"**. It loads a synthetic dataset for Fieldnote,
a fictional meeting notes app, with six campaigns across Google, Reddit and
LinkedIn, a 14 day budget and saved research topics. Try **"How should I
split next fortnight's budget?"** or **"What came up in research this
week?"**. To see the raw data, run `uv run campaign-mcp demo`.

### 4. Check your setup (1 minute)

```sh
uv run campaign-mcp doctor
```

`doctor` reads only local files and your environment. It lists each
platform as connected, expired or not connected, and prints the command that
fixes each item. Items marked `!` are not set up yet or need attention, and
only items marked `✗` make the check fail.
After you connect a platform, run `uv run campaign-mcp doctor --online` to
confirm the platform accepts the sign-in. Add `--json` for machine-readable
output or `--platform reddit` to check one platform.

### 5. Connect your ad platforms

There are two ways to connect:

- **Self-hosted with your own apps (default).** You register a developer app on
  each platform and sign in with it, as described below. Tokens stay on your
  machine and never pass through anyone else's servers.
- **Quick start via the Telos gateway (optional).** Install the
  `campaign-mcp-telos` package from [Telos](https://telosplatforms.com) and run
  `campaign-mcp login --via telos`. It opens a browser approval for Reddit,
  LinkedIn and Google Ads through the gateway, and signs in to X Ads with
  Telos's registered X app, so you don't need developer apps for those. Meta,
  TikTok, Microsoft Advertising and Apple Ads still use your own apps.

  **Privacy:** for Reddit, LinkedIn and Google the Telos gateway's provider
  apps sign you in, so Telos holds those refresh tokens and issues your local
  access tokens. The X token stays on your machine.
  Like self-hosted sign-in, it requests full access by default: ads write,
  LinkedIn reporting and LinkedIn Page posting. Add `--read-only` to grant
  read and reporting access only. Your ad data is read directly from each
  platform by your local server, not through the gateway. Revoke access at any
  time in each platform's connected-apps settings.

Connect only the platforms you advertise on. Each one uses a developer app
that you register yourself, so your credentials never pass through anyone
else's servers. Tokens are saved in user-only files under
`~/.config/campaign-mcp/` (or `$XDG_CONFIG_HOME/campaign-mcp/`).

| Platform | What you create | Typical wait | Sign-in command |
| --- | --- | --- | --- |
| Reddit Ads | Developer app in Reddit Ads | None | `campaign-mcp login --provider reddit` |
| X Ads | Developer app with Ads API access | X reviews Ads API access | `campaign-mcp login --provider x` |
| Google Ads | Cloud project and OAuth client | Production accounts need Explorer access | `gcloud auth application-default login` |
| LinkedIn Ads | Developer app with the Advertising API product | LinkedIn reviews the request | `campaign-mcp login --provider linkedin` |
| Meta Ads (reporting) | Meta app with Facebook Login | None in development mode | `campaign-mcp login --provider meta` |
| Meta Ads (creating ads) | Nothing; uses Meta's official MCP | None | Sign in through your MCP client |
| TikTok Ads | TikTok for Business developer app | TikTok reviews new apps | `campaign-mcp login --provider tiktok` |
| Microsoft Advertising | Entra app registration and a developer token | None for the developer token | `campaign-mcp login --provider microsoft` |
| Apple Ads | API user and a public key in Apple Ads | None | `campaign-mcp login --provider apple` |

**Reddit Ads.** In [Reddit Ads](https://ads.reddit.com), open **Business** →
**Developer Portal** → **Developer Applications** and click **Create App**.
Set the redirect URI to `http://127.0.0.1:8765/reddit/callback`. The **App ID**
is your client ID. Keep the **Secret** private; the login prompts for it, or
reads it from `REDDIT_ADS_CLIENT_SECRET`.

```sh
uv run campaign-mcp login --provider reddit --client-id YOUR_REDDIT_APP_ID
```

**X Ads.** Register an X developer app with Ads API access and use its OAuth
2.0 client ID. See [Connect X Ads](#connect-x-ads) for the details.

```sh
uv run campaign-mcp login --provider x --client-id YOUR_X_CLIENT_ID
```

**Google Ads.**

1. In the [Google Cloud console](https://console.cloud.google.com/), create a
   project and enable the **Google Ads API**.
2. Configure the OAuth consent screen, add yourself as a test user, then
   create an OAuth client of type **Desktop app** and download its JSON file.
3. Install the [gcloud CLI](https://cloud.google.com/sdk/docs/install) and run:

```sh
gcloud auth application-default login --client-id-file=CLIENT_SECRET.json \
  --scopes=https://www.googleapis.com/auth/adwords,https://www.googleapis.com/auth/cloud-platform
gcloud auth application-default set-quota-project YOUR_PROJECT_ID
```

A new project has test access, which works only with Google Ads test
accounts. Apply for Explorer access or higher to read and change a
production account. See the
[Google Ads MCP setup guide](https://developers.google.com/google-ads/api/docs/developer-toolkit/mcp-server)
for access levels, and set `GOOGLE_ADS_LOGIN_CUSTOMER_ID` if you sign in
through a manager account.

**LinkedIn Ads.** In the
[LinkedIn Developer Portal](https://www.linkedin.com/developers/apps), create
an app linked to your company Page and request the **Advertising API**
product. LinkedIn must also enable native OAuth with PKCE for the app. Both
are reviewed by LinkedIn, so start this one first. Once approved:

```sh
uv run campaign-mcp login --provider linkedin --client-id YOUR_LINKEDIN_CLIENT_ID
```

**Meta Ads.** For creating and editing ads, add Meta's official server to your
client and sign in when it asks:
`claude mcp add --transport http meta-ads https://mcp.facebook.com/ads`.
To include Meta in `ads_summary` and the read-only Meta tools, see
[Connect Meta Ads reporting](#connect-meta-ads-reporting).

**TikTok, Microsoft Advertising and Apple Ads.** See
[Connect TikTok, Microsoft Advertising and Apple Ads](#connect-tiktok-microsoft-advertising-and-apple-ads).

Every login requests the broadest access each platform offers this tool,
including write, so you sign in once and every feature works. Writes still
go through you: new ads are created paused after you approve them in the
terminal (`approve-ad`), and budget, pause and resume changes need
`approve-spend`. Add `--read-only` to any login to grant read and reporting
access only. TikTok, Microsoft Advertising and Apple Ads set permissions in
the developer app or API user role rather than at sign-in, so give that app or
role the access you want.

### 6. Optional features

- **Research.** Topics are saved locally with no keys. To run searches, set
  `XAI_API_KEY` and `PERPLEXITY_API_KEY` for the research worker. See
  [Campaign research](#campaign-research).
- **Landing pages.** Install the [GitHub CLI](https://cli.github.com/) and run
  `gh auth login`. Campaign MCP downloads a pinned, checksum-verified copy of
  the Impeccable skill the first time it builds a page.

Run `uv run campaign-mcp doctor` again. When it says **Ready**, ask your agent
**"Show me my ads summary"**.

## Connect X Ads

1. In the [X developer portal](https://developer.x.com/), create or select an app
   with Ads API access and enable **OAuth 2.0** as a public (native) client.
2. Add the callback `http://127.0.0.1:8765/x/callback`.
3. Sign in with the app's OAuth 2.0 client ID. Login requests ads read, ads
   write and media permissions (`--read-only` asks for read only).

```sh
export X_ADS_CLIENT_ID=YOUR_X_CLIENT_ID   # or pass --client-id
campaign-mcp login --provider x
campaign-mcp status --provider x
```

The browser grants consent and the local profile stores the rotating token
together with the client ID used to refresh it. `status` verifies tool
discovery on X's Ads MCP.

## Connect LinkedIn

1. In the [LinkedIn Developer Portal](https://www.linkedin.com/developers/apps),
   create or select an app and request the **Advertising API** product.
2. Ask LinkedIn to enable
   [native OAuth with PKCE](https://learn.microsoft.com/en-us/linkedin/shared/authentication/authorization-code-flow-native)
   for the app. It must expose the read-only `r_ads` scope.
3. Run the following from the checkout with Python 3.11+ and
   [uv](https://docs.astral.sh/uv/). The client ID is public.

```sh
uv run campaign-mcp login --client-id YOUR_LINKEDIN_CLIENT_ID
uv run campaign-mcp status
```

The login opens LinkedIn in the system browser. The user chooses whether to
authorize read-only ad account access. The token is saved in a user-only file
at `$XDG_CONFIG_HOME/campaign-mcp/linkedin.json` (default
`~/.config/campaign-mcp/linkedin.json`). Run login again to renew an expired or
revoked grant.

For LinkedIn Ads write access, add the advertiser's account under **Products**
→ **Advertising API** → **View Ad Accounts** for apps on Development Tier.
Verify your ad account role allows the requested changes. Then run:

```sh
campaign-mcp login --provider linkedin --client-id YOUR_LINKEDIN_CLIENT_ID
```

The prompt requests `rw_ads`, `r_ads_reporting` and `w_organization_social`
and saves the resulting grant locally. Add the Community Management API (or
Share on LinkedIn) product to your app for `w_organization_social`; without
it LinkedIn rejects the sign-in, and `--read-only` signs in without it.

### Prepare a paused LinkedIn Single Image Ad

Choose the `Single Image Ad` format in the shared preview. The current writer
supports US and Canada, an English locale, and a new campaign in a verified
existing campaign group. Include one approved image and a daily budget in the
account currency such as `CAD 10/day`. Use the audience settings
`{"locale": "en_US", "audience_expansion": false, "offsite_delivery": false}`.

LinkedIn requires the image and the Direct Sponsored Content author to belong
to the same Page. Creating the ad uses `rw_ads`, and uploading the Page image
requires a grant with `w_organization_social` (requested by default)
and the appropriate Page role.
After the advertiser approves the exact revision, use
`linkedin_ads_create_paused_ad`. A new campaign is created paused. LinkedIn
requires creative review before the creative can be set to paused. Use
`submit_for_review=true` only after the advertiser authorizes submission.
The creative is marked active for review while the verified paused campaign
prevents delivery. The creative has no organic feed distribution. Repeat the
call for the same revision to check the review and pause the creative once
LinkedIn approves it.

## Connect Reddit Ads

Create a [Reddit Ads developer application](https://ads-api.reddit.com/docs/v3/guides/quick-start/create-dev-app)
with the redirect URI `http://127.0.0.1:8765/reddit/callback`. Use an app reserved
for this callback. Run the following from this checkout and enter the app secret
at the terminal prompt or supply it through `REDDIT_ADS_CLIENT_SECRET`.

```sh
uv run campaign-mcp login --provider reddit --client-id YOUR_REDDIT_ADS_CLIENT_ID
uv run campaign-mcp status --provider reddit
```

Campaign MCP saves the short-lived token in a user-only
`reddit.json` beside the LinkedIn credential file. The app secret is needed for
the OAuth exchange and stays out of the credential file and the MCP responses.
Run login again after expiration. Call `reddit_ads_auth_status` to verify the
connection.

Login asks for `adsread` and `adsedit` by default, so paused ad copies and
spend changes work after one sign-in (`--read-only` asks for `adsread` alone).
The client secret is entered locally as above, and the token response must
confirm both scopes.

Use `reddit_ads_preview_paused_copy` to review the exact source post, audience,
and reused campaign and ad group for a new ad name. After user authorization,
call `reddit_ads_create_paused_copy` with the same account, source ad, name, and
revision. The tool requests `PAUSED` and reads the new ad back. If the write
times out, repeat the same call to check for the existing ad without creating
another one. A copy of a text ad keeps any pricing link embedded in the post.

Use `reddit_ads_list_businesses` and `reddit_ads_list_ad_accounts` to find an
account, then call `reddit_ads_list_campaigns`, `reddit_ads_list_ads`, and
`reddit_ads_get_performance`. The tools follow Reddit's pagination, request
read-only access, and preserve the API's metric units. For example, divide
`spend` by 1,000,000 to display it in the account currency. Use `CAMPAIGN_ID` or
`AD_ID` to report per entity. Supply explicit hourly UTC start and end timestamps.
See the [Reddit report reference](https://ads-api.reddit.com/docs/v3/api/get-a-report)
for supported fields and breakdowns.

## Add the MCP server

Run the command for your client with the absolute path to this checkout.

```sh
codex mcp add campaign -- uv --directory /absolute/path/to/campaign-mcp run campaign-mcp serve
claude mcp add --transport stdio campaign -- uv --directory /absolute/path/to/campaign-mcp run campaign-mcp serve
```

Call `linkedin_auth_status` from your MCP client to verify the connection.

## List ads and report performance

Ask your MCP client **“Show me my ads summary”** or run `campaign-mcp summary`
with the same credential profile. The summary includes spend, impressions,
clicks, eCPM, CPC, and CTR overall and by platform for the last seven complete
calendar dates. Use `--days 30`, both `--start-date` and `--end-date` for an
inclusive date range, or repeat `--platform` to filter. Google, Meta, X,
TikTok and Microsoft Advertising use each account's time zone. Reddit,
LinkedIn and Apple Ads use UTC. Without `--platform`, platforms you have not
connected are listed as `not_connected` and do not make the summary partial.
X Ads uses the Ads API `stats` endpoint with your OAuth 2.0 sign-in and counts
`billed_charge_local_micro` as spend for the `ALL_ON_TWITTER` placement.

The rollup recalculates rates from the underlying totals and groups monetary
metrics by currency without applying exchange rates. It identifies missing
platforms and accounts and labels incomplete results as partial. Google manager
accounts require direct advertiser-account access for inclusion. Platform click
definitions can differ. Conversion metrics remain available in per-platform
reports, where each platform's attribution rules apply.

Ask your MCP client to list ads and show delivery status before running a
performance report. Inventory includes ads with no activity in the report dates.

- Reddit lists campaigns, ad groups, and ads. Its performance tool accepts
  documented fields and breakdowns, including conversion, reach, and video
  metrics where available. Spend, eCPM, and CPC are in millionths of the
  account currency.
- Google uses `google_ads_search` for inventory and advanced read-only GAQL
  reports. `google_ads_get_performance` returns account, campaign, ad group, or
  ad metrics in the account currency, with optional daily breakdowns.
- LinkedIn uses `linkedin_ads_list_inventory` for ad accounts, campaign groups,
  campaigns, and ads. `linkedin_ads_get_performance` supports LinkedIn's
  Analytics Finder pivots, daily breakdowns, and custom metric fields.
  LinkedIn login always requests `r_ads_reporting`, together with write and
  Page permissions unless you add `--read-only`.

- TikTok uses `tiktok_ads_list_advertisers`, `tiktok_ads_list_campaigns`,
  `tiktok_ads_list_ad_groups` and `tiktok_ads_list_ads`.
  `tiktok_ads_get_performance` reports at advertiser, campaign, ad group or ad
  level in the advertiser's currency and time zone.
- Microsoft Advertising uses `microsoft_ads_list_accounts`,
  `microsoft_ads_list_campaigns` and `microsoft_ads_list_ad_groups`.
  `microsoft_ads_get_performance` runs an account, campaign or ad group report.
- Apple Ads uses `apple_ads_list_ad_accounts`, `apple_ads_list_campaigns` and
  `apple_ads_list_ad_groups`. `apple_ads_get_performance` returns App Store
  campaign, ad group, keyword or search term reports with spend, impressions,
  taps and installs.
- Meta uses `meta_ads_list_ad_accounts`, `meta_ads_list_campaigns` and
  `meta_ads_get_performance` (Insights at account, campaign, ad set or ad level).

The Google and LinkedIn performance tools return spend, impressions, clicks,
CTR as a percentage, eCPM, CPC, conversions, conversion value, CPA, and ROAS.
Unavailable metrics and ratios with a zero denominator are null.

## Connect TikTok, Microsoft Advertising and Apple Ads

Each platform uses an app or API user that you create yourself. Secrets are
entered at a terminal prompt or read from the environment, and only the tokens
the connector needs are saved in user-only files in your profile.

**TikTok Ads.** In the [TikTok API for Business portal](https://business-api.tiktok.com/portal),
create a developer app with the Ad Account Management and Reporting
permissions (add Campaign Management to change budgets and status). Set the
advertiser redirect URL to `http://127.0.0.1:8765/tiktok/callback`. TikTok
reviews new apps before they work. Then sign in and choose the advertiser
accounts to authorize:

```sh
export TIKTOK_ADS_APP_SECRET=...   # or enter it at the prompt
uv run campaign-mcp login --provider tiktok --client-id YOUR_TIKTOK_APP_ID
```

The app secret is used once for the token exchange and is not saved.

**Microsoft Advertising.** Register an app in
[Microsoft Entra](https://entra.microsoft.com) under **App registrations**, with
supported account types that include personal Microsoft accounts, and add a
**Mobile and desktop applications** redirect URI
`http://127.0.0.1/microsoft/callback`. No client secret is needed. Get a
developer token from the
[Microsoft Advertising Developer Portal](https://developers.ads.microsoft.com/Account).
Campaign MCP uses the v13 REST API, since Microsoft turns off the SOAP API on
31 January 2027.

```sh
export MICROSOFT_ADS_DEVELOPER_TOKEN=...   # or enter it at the prompt
uv run campaign-mcp login --provider microsoft --client-id YOUR_ENTRA_APP_CLIENT_ID
```

The access token renews with the saved refresh token. The developer token is
saved in a user-only `microsoft-app.json`.

**Apple Ads.** Apple Ads uses the
[Apple Ads Platform API](https://developer.apple.com/documentation/apple-ads-platform-api),
which replaces the Campaign Management API v5 that Apple shuts down on
26 January 2027. An account administrator invites you as an API user. Then
create a key pair and upload the public key in **Account Settings** → **API**:

```sh
openssl ecparam -genkey -name prime256v1 -noout -out private-key.pem
openssl ec -in private-key.pem -pubout -out public-key.pem
uv run campaign-mcp login --provider apple --client-id SEARCHADS.xxxx \
  --team-id SEARCHADS.xxxx --key-id xxxx --private-key private-key.pem
```

The login signs a client secret with your private key. The secret is valid for
up to 180 days and mints hourly access tokens. Only the signed secret is saved,
not the private key. `campaign-mcp doctor` warns two weeks before it expires;
run the login again to renew it.

Apple Ads builds ads from your App Store product pages, so Campaign MCP does
not upload creative to Apple. It reports App Store campaigns and changes their
budgets and status.

**Verification status.** The TikTok, Microsoft Advertising, Apple Ads, Meta
reporting and X summary connectors are tested against mocked responses that
follow each platform's documentation as of December 2026. They have not yet
been run against live ad accounts. Please open an issue with the request and
the redacted response if a platform answers differently.

## Connect Meta Ads reporting

Meta's official MCP server stays the way to create and edit Meta ads. To add
Meta to `ads_summary` and the read-only Meta tools, create a
[Meta app](https://developers.facebook.com/apps) with **Facebook Login** and
the Marketing API, add `http://127.0.0.1:8765/meta/callback` as a valid OAuth
redirect URI, and sign in. Campaign MCP requests `ads_read`,
`ads_management` and `business_management` (`--read-only` asks for `ads_read`
alone), uses Graph API v27.0, and keeps the 60 day long-lived token. Its Meta
tools only read today. Add these permissions to the app's Marketing API use
case; outside your own business they need Meta's app review.

```sh
export META_APP_SECRET=...   # or enter it at the prompt
uv run campaign-mcp login --provider meta --client-id YOUR_META_APP_ID
```

## Connect Google Ads and Meta Ads

Add the official servers alongside Campaign MCP in the same MCP client. Each
server uses its own account authorization.

For Google Ads, enable the API in a Google Cloud project and configure
Application Default Credentials with the Google Ads scope. To use a production
ad account, the project also needs an appropriate API access level. Follow the
[Google Ads MCP setup guide](https://developers.google.com/google-ads/api/docs/developer-toolkit/mcp-server).
The example below uses `uvx` to run the version listed in the guide.

```sh
codex mcp add google-ads -- uvx --from google-ads-mcp==0.0.6 google-ads-mcp
codex mcp add meta-ads --url https://mcp.facebook.com/ads
```

For Meta, follow [Meta's connection instructions](https://www.facebook.com/business/help/1456422242197840)
to sign in and authorize an eligible ad account. If your host needs a custom OAuth
client, use the [Meta developer setup](https://developers.facebook.com/documentation/ads-commerce/ads-ai-connectors/ads-mcp-server/ads-mcp-server-get-started).

## Start a campaign

Say **campaign** or **start a campaign** in a chat with Campaign MCP connected.
In Claude Code, use the MCP prompt `/mcp__campaign-mcp__campaign` when the server
is registered as `campaign-mcp`.

1. Give a campaign topic. The agent asks for a `DESIGN.md` or an example landing
   page only if the corresponding reference is missing.
2. Choose one or more ad platforms. The agent generates a graphic for each
   platform and shows them for approval.
3. After you approve the graphics, the agent uses Impeccable to build and
   show the accompanying landing page.
4. Confirm the reviewed page and its publishing destination. The agent
   publishes the landing page and verifies the live URL.

Ad uploads and activation use their own approval workflow.

## Check creative references before making ads

Before drafting copy, generating images, preparing a preview, or creating any
ad including a paused copy, the host checks for a usable `DESIGN.md` and a
working example landing page for the advertiser. Check the brand library with
`get_brand_design`, as well as the current project and user-provided references.
If either is missing or unusable, ask the user for the file or page. If they
cannot provide it, ask whether to create it from their website and request the
website URL if needed. Continue with ads once both references are ready.

Assume a new ad should have an accompanying landing page. If the user hasn't
asked for one or supplied the destination, ask once whether to build it.
Combine the offer with any question about missing references.

Use `save_example_landing_page` to remember a verified example page's URL or
absolute local path. Campaign MCP stores the reference beside the brand's
`DESIGN.md`. The page can stay local and should only be published on request.

## Prepare a shared ad preview

Import the original image and any proposed variations into your local preview
store. Pass the returned image IDs to the MCP tools.

```sh
campaign-mcp import-ad-image /path/to/minimax-m4.png
```

Call `prepare_ad` with a shared image, headline, description, destination URL,
countries, and audience brief. Add a proposal for each selected ad account,
including its format, exact audience, and the campaign or group to reuse or
create. The host can propose different images and headlines when a platform
needs them. Show the JSON preview and render the images with
`ad_preview_image` before asking the advertiser to review it. The Reddit
`reddit_ads_list_ad_groups` tool returns the targeting for existing groups.

Use the proposal's draft ID and revision to approve selected platforms from an
interactive terminal. The command displays the platform proposals and asks
for confirmation.

```sh
campaign-mcp approve-ad DRAFT_ID REVISION reddit meta google linkedin
```

`ad_preview_status` shows approvals. To edit a preview, call `prepare_ad`
with its draft ID and expected revision. The edit clears approval for
any platform whose executable proposal changed. Previews, imported images,
and approvals are saved locally under the Campaign MCP configuration directory.
For an existing Reddit post and audience, the Reddit copy tools above handle
the paused ad creation directly. Uploading a newly prepared creative is a
separate workflow.

## Create a paused Google Responsive Display ad

Use the Google Ads scope and an API-enabled Cloud project with Explorer access
or higher for a production account. Install the optional Google auth dependency
with `uv sync --extra google`. Campaign MCP reads the same Application Default
Credentials as the official Google Ads MCP server.

Prepare a Google preview with format `Responsive Display`, a proposed new
campaign and ad group, and an average daily budget in the account currency
(for example `CAD 10/day`). For this workflow, set the audience to
`{"location_mode": "presence", "optimized_targeting": false}` and set the
countries on the shared brief. Specify the business name and long headline
as `business_name` and `long_headline`, and supply the approved asset IDs as
`landscape_image_id` and `square_image_id` in `extra_creative`. Include both
images in the Google variant's image list.

Call `google_ads_create_paused_ad` with the preview's draft ID and revision.
The default is validate-only. Review and approve the exact preview, then call
again with `validate_only=false`. Campaign MCP creates the campaign, ad group
and ad paused in one Google Ads API request. It reads back the three statuses,
the approved location settings and the destination. Retry with the same
preview after a connection failure to check the existing campaign first.

## Change budgets, pause or resume campaigns

Campaign MCP can set a daily budget, pause, or resume a Google Ads,
LinkedIn, Microsoft Advertising or Apple Ads campaign, or a Reddit or TikTok
campaign or ad group. Each change needs the
advertiser's approval in their own terminal, the same way as ad creation.

1. `get_spend_state` reads the current status and daily budget.
2. `prepare_spend_change` saves a proposal such as `set_daily_budget` with
   `USD 25/day`, `pause`, or `resume`. It writes nothing to the ad platform and
   returns the before and after values with an approval command.
3. The advertiser reviews and approves that exact revision:

   ```sh
   campaign-mcp approve-spend CHANGE_ID REVISION
   ```

4. `apply_spend_change` writes the change and reads it back to verify it.

The change is refused if the live value moved after the proposal was prepared.
Calling `apply_spend_change` again after a lost response verifies the change
without writing twice. Budgets use the account currency. Google refuses
shared budgets. Reddit campaigns without campaign budget optimization keep
budgets on their ad groups, so pass `level="ad_group"` for those. TikTok
campaigns without a campaign budget work the same way. Microsoft Advertising
refuses shared budgets. Writes need
the provider's write authorization: Google Ads credentials with write access,
`rw_ads` for LinkedIn, or `adsedit` for Reddit. Both are requested by
default unless you signed in with `--read-only`. TikTok, Microsoft
Advertising and Apple Ads use the permissions of the app or API user role you
set up. `list_spend_changes`
shows past proposals. These tools run only in the local server, not in hosted mode.

## Use Ads Manager when an MCP action is unavailable

Campaign MCP sends this workflow to the host when it connects. Use the tools
available from the connected platform MCP first. When a step is unavailable
through MCP, use the host's browser tool in the platform's official Ads Manager.
For example, upload a Google creative with the Google Ads MCP and use Google Ads
Manager to attach the asset to an ad. Keep the original account, creative,
targeting, budget, and requested draft or live status. Check the current state
before retrying a write that may have succeeded, and verify the result in the
platform. The host needs browser access and any required user approvals.

## Build a landing page from a reference site

Campaign MCP automatically downloads a pinned [Impeccable skill](https://impeccable.style/docs/new-work/)
the first time the agent builds a landing page. The first download uses the
GitHub CLI (`gh`) and verifies the archive checksum. Later calls use the copy
cached in the Campaign MCP profile.

Follow the skill and the brand's `DESIGN.md`. Ask a focused question if the
audience, hook, offer, primary action, or destination is unclear. Match the
ad's promise and keep copy concise.

1. Hero banner with the hook, a background image, and the primary CTA.
2. One short section with the details visitors need.
3. Closing banner with the same focused CTA.

Check legibility over the hero image and test the CTA on desktop and mobile.

Tell the agent the brand, the landing-page goal, the destination project, and a
reference website URL. The host uses `get_brand_design` with a stable brand
identifier, such as `acme`. If no design exists, it inspects the reference site
at desktop and mobile sizes and uses `save_brand_design` to store Markdown that
records the source URL, observed design patterns and uncertainties. The library
stores a real file at `$XDG_CONFIG_HOME/campaign-mcp/brands/BRAND/DESIGN.md`
(default `~/.config/campaign-mcp/brands/BRAND/DESIGN.md`). Existing files are
never overwritten by `save_brand_design`; edit a file explicitly to revise it.

### Add the page to an existing marketing site

Use the closest existing campaign or marketing page as a technical reference.
Read the project's instructions and follow its routing or content configuration
for the page location and URL. Check for collisions and preserve the site's
locale, navigation, and indexing conventions. Ask which site or URL to use if
the workspace leaves that choice unclear.

Compose the page from the site's shared layout, sections, design tokens, and
CTA or form components. Use existing metadata and tracking helpers where needed.
Run the site's checks and open the new route directly on desktop and mobile.
Include the page location and preview URL in the review, then use the site's
existing deployment workflow after publication is approved.

Example: “Build a landing page for our spring launch campaign in this project. Use
brand `acme` and https://acme.example/ as the reference.”


## Campaign research

Campaign MCP keeps your research topics and their findings in
`~/.config/campaign-mcp/research.sqlite3` by default. Set `XDG_CONFIG_HOME`
to use another profile directory. Use the same setting for the MCP process and
the worker. Saving a topic and reading findings work without an account or
provider keys.

Tell your agent “Track inference pricing and new model releases for campaigns”
to save both topics. Adding a topic preserves the topics already saved. To
collect results, set `XAI_API_KEY` and `PERPLEXITY_API_KEY` in the worker's
private environment. Grok searches X and evaluates the evidence. Perplexity
searches Reddit and news. The worker sends the topic to these providers.

- Run `campaign-mcp research-now` to search all saved topics immediately, or use
  `--topic "inference pricing"` to search one saved topic.
- Run `campaign-mcp research-worker` in a separate terminal or in your OS
  service manager for the **11 AM and 4 PM Eastern** schedule. Claude Code
  can close while the worker runs. Leave the computer awake for on-time
  runs. If a run is missed, the worker can catch up when it next starts.
- Ask your agent “What campaign opportunities came up this week?” to read
  saved findings across topics. Name a topic to filter the findings.

### Persistent sandbox storage

Set `CAMPAIGN_MCP_SANDBOX_FILE` to an absolute path on the user's persistent
sandbox disk. Use the same path for `serve`, draft CLI commands, and research.
Research topics and findings, brand references, drafts, and their images use
this SQLite file. With the setting unset, Campaign reads its existing profile
files from the usual locations.

A sandbox scheduler can invoke `campaign-mcp research-due` with the same
setting at 11 AM and 4 PM in `America/Toronto`. The command searches topics
that are due and skips topics already running. A scheduler that
runs outside the sandbox can wake it before invoking the command. The command
still needs a configured research provider connection to collect findings.

## Extensions

Campaign MCP loads optional packages that register a `Plugin` under the
`campaign_mcp.plugins` entry point group (see `src/campaign_mcp/plugins.py`).
A plugin can add MCP tools or replace a core tool of the same name, add CLI
commands and server instructions, or register a hosted sign-in broker with
`oauth.set_sign_in_broker`. The core never needs one.

## Read product analytics (GA4 and PostHog)

Campaign MCP reads your own analytics so ad results can be tied to what users
do in the product. These tools are read-only and run locally with credentials
you already have.

**Google Analytics 4.** Install with the google extra and sign in with
Application Default Credentials that include the read-only Analytics scope:

```sh
gcloud auth application-default login \
  --scopes=https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform
uv run campaign-mcp status --provider ga4
```

A service account key in `GOOGLE_APPLICATION_CREDENTIALS` with Viewer access to
the property also works. Tools: `ga4_auth_status`, `ga4_list_properties` and
`ga4_run_report` (any GA4 metrics and dimensions for a date range).

**PostHog.** Create a personal API key with only the **Query Read** permission
and set:

```sh
export POSTHOG_PERSONAL_API_KEY=phx_...
export POSTHOG_PROJECT_ID=12345
export POSTHOG_HOST=https://us.posthog.com   # or https://eu.posthog.com
uv run campaign-mcp status --provider posthog
```

Tools: `posthog_auth_status`, `posthog_get_event_trends` (daily events and
unique users for events such as `$pageview` or your signup event) and
`posthog_query` (a single HogQL `SELECT`).

## No outreach

Campaign MCP covers ads, spend, analytics, research, creative and landing
pages. It never sends emails, DMs, comments or other messages to people. See
[NO_OUTREACH.md](NO_OUTREACH.md); CI fails if sending code is added.

## Development

```sh
uv sync --extra google --group dev
uv run pytest
```

GitHub Actions runs the same tests on Python 3.11, 3.12 and 3.13.

## License

Campaign MCP is released under the [MIT License](LICENSE).
