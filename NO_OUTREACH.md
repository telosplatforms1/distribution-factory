# No-outreach policy

Campaign MCP helps you grow an app with paid ads, analytics, research, landing
pages and ad creative. It does **not** send messages to people. This is a hard
boundary for the project, and `tests/test_no_outreach.py` enforces it in CI.

## In scope

- Ad account reporting, inventory and spend analysis
- Paused ad creation from a preview the advertiser approved locally
- Read-only product and web analytics (Google Analytics 4, PostHog)
- Market and audience research that reads public sources
- Brand design references, ad creative and landing pages

## Out of scope

Campaign MCP must not contain code or tools that send a message to a person or
publish to a public conversation on the user's behalf. That includes:

- Email, SMS, push notifications or voice calls
- Direct messages or InMail on any platform (LinkedIn, X, Reddit, Instagram, Facebook, Discord, Telegram, WhatsApp, Slack)
- Comments, replies or organic posts on social platforms or forums
- Connection requests, follows or invitations
- Email or sales sequences and CRM outreach (Apollo, Outreach, HubSpot sequences, Mailchimp, SendGrid, Resend and similar)

Ads are not outreach under this policy: they are paid placements the
advertiser approves and the platform reviews. LinkedIn ads use dark posts that
are never distributed to a feed.

## How the guard works

`tests/test_no_outreach.py` fails when any of these appear:

1. An import of a messaging SDK, such as `smtplib`, `twilio`, `sendgrid` or `slack_sdk`.
2. A string in the source that names a known sending endpoint, such as Gmail
   `messages/send`, Slack `chat.postMessage`, X `dm_conversations`, Reddit
   `/api/compose` or `/api/comment`, or the Twilio, SendGrid, Mailgun and Resend APIs.
3. A registered MCP tool whose name contains a sending word, such as `send`,
   `email`, `dm`, `message`, `reply`, `comment`, `invite` or `outreach`.
4. A runtime dependency in `pyproject.toml` that is a messaging SDK.

The lists live in the test. Do not weaken them to make a change pass. A change
that needs to message people belongs in a different project.
