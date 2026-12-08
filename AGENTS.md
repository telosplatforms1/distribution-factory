## Campaign MCP development

Campaign MCP is an open source, local-first MCP server. The public core must run
entirely on the user's own provider apps and credentials: their LinkedIn, Reddit,
X, Meta, TikTok and Microsoft Entra apps, Apple Ads API keys, Google Application
Default Credentials, and their own xAI
and Perplexity keys for research. Do not add hardcoded client IDs, hosted
endpoints, or vendor-specific services to the core.

Hosted deployments and vendor integrations belong in separate packages that
register a `campaign_mcp.plugins` entry point (see `src/campaign_mcp/plugins.py`).

Campaign MCP does not send messages to people. Keep outreach (email, DMs,
comments or other AI-generated messages) out of scope.

Campaign research defaults to SQLite in the Campaign MCP profile. The local
worker uses Grok for X and Perplexity for Reddit and news.

Run the tests with `uv sync --extra google` and `uv run pytest`.
