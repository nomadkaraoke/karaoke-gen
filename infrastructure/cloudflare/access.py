"""Zero Trust: organization (protected), identity provider, service token and self-hosted Access apps.

Adopted from the live account with `pulumi import` (2026-10-15); see README.md.
"""
import pulumi
import pulumi_cloudflare as cloudflare

from ids import ACCOUNT_ID, ZONE_IDS

access_organization = cloudflare.ZeroTrustOrganization("access-organization",
    account_id=ACCOUNT_ID,
    auth_domain="nomadkaraoke.cloudflareaccess.com",
    name="Nomad Karaoke",
    strict_service_token_auth=True,
    opts=pulumi.ResourceOptions(protect=True))
access_idp_onetimepin = cloudflare.ZeroTrustAccessIdentityProvider("access-idp-onetimepin",
    account_id=ACCOUNT_ID,
    config={},
    name="One-time PIN",
    type="onetimepin")
# Google login. OAuth web client "Cloudflare Access (nomadkaraoke.cloudflareaccess.com)" in GCP project
# nomadkaraoke (created in the console 2026-10-16; redirect URI .../cdn-cgi/access/callback). Apps don't
# set allowed_idps, so every IdP is offered on the login page; policies still gate by email.
_config = pulumi.Config()
access_idp_google = cloudflare.ZeroTrustAccessIdentityProvider("access-idp-google",
    account_id=ACCOUNT_ID,
    config={
        "client_id": _config.require("googleOauthClientId"),
        "client_secret": _config.require_secret("googleOauthClientSecret"),
    },
    name="Google",
    type="google")
access_service_token_claude_code_kjbox = cloudflare.ZeroTrustAccessServiceToken("access-service-token-claude-code-kjbox",
    account_id=ACCOUNT_ID,
    duration="forever",
    enabled=True,
    name="claude-code-kjbox")

# Reusable policies (the rules themselves live here, not in the dashboard). session_duration is
# pinned to the apps' 730h because a reusable policy otherwise imposes Cloudflare's 24h default.
policy_kj_controller_users = cloudflare.ZeroTrustAccessPolicy("access-policy-kj-controller-users",
    account_id=ACCOUNT_ID,
    name="KJ Controller: Andrew, David, @nomadkaraoke.com, @beveridge.uk",
    decision="allow",
    session_duration="730h",
    includes=[
        {"email": {"email": "andrew.d.beveridge@gmail.com"}},
        {"email": {"email": "david.t.axe@gmail.com"}},
        {"email_domain": {"domain": "nomadkaraoke.com"}},
        {"email_domain": {"domain": "beveridge.uk"}},
    ])
policy_kj_controller_service_token = cloudflare.ZeroTrustAccessPolicy("access-policy-kj-controller-service-token",
    account_id=ACCOUNT_ID,
    name="KJ Controller: claude-code-kjbox service token",
    decision="non_identity",
    includes=[{"service_token": {"token_id": access_service_token_claude_code_kjbox.id}}])
policy_fiverrbot_users = cloudflare.ZeroTrustAccessPolicy("access-policy-fiverrbot-users",
    account_id=ACCOUNT_ID,
    name="FiverrBot: Andrew only (explicit emails)",
    decision="allow",
    session_duration="730h",
    includes=[
        {"email": {"email": "andrew.d.beveridge@gmail.com"}},
        {"email": {"email": "andrew@beveridge.uk"}},
        {"email": {"email": "admin@nomadkaraoke.com"}},
    ])
access_app_fiverrbot_nomadkaraoke_com = cloudflare.ZeroTrustAccessApplication("access-app-fiverrbot-nomadkaraoke-com",
    account_id=ACCOUNT_ID,
    app_launcher_visible=True,
    destinations=[{
        "type": "public",
        "uri": "fiverrbot.nomadkaraoke.com",
    }],
    domain="fiverrbot.nomadkaraoke.com",
    http_only_cookie_attribute=True,
    name="FiverrBot noVNC",
    policies=[{"id": policy_fiverrbot_users.id, "precedence": 1}],
    session_duration="730h",
    type="self_hosted")
access_app_kjbox_nomadkaraoke_com = cloudflare.ZeroTrustAccessApplication("access-app-kjbox-nomadkaraoke-com",
    account_id=ACCOUNT_ID,
    app_launcher_visible=True,
    destinations=[{
        "type": "public",
        "uri": "kjbox.nomadkaraoke.com",
    }],
    domain="kjbox.nomadkaraoke.com",
    http_only_cookie_attribute=True,
    name="KJ Controller",
    policies=[
        {"id": policy_kj_controller_users.id, "precedence": 1},
        {"id": policy_kj_controller_service_token.id, "precedence": 2},
    ],
    session_duration="730h",
    type="self_hosted")

# Autopilot approval server (autopilot.nomadkaraoke.com, tunnel nomad-autopilot). The whole host is
# Andrew-only (same explicit-email policy as FiverrBot); the server also verifies the Access JWT
# itself against this app's AUD tag (exported). Approve/Pause links tapped from ntfy have no Access
# session, so `/a/*` is a separate, more specific app with a Bypass policy: those URLs carry
# HMAC-signed tokens that the server checks.
policy_autopilot_action_links_bypass = cloudflare.ZeroTrustAccessPolicy("access-policy-autopilot-action-links-bypass",
    account_id=ACCOUNT_ID,
    name="Autopilot: signed action links (bypass, server checks HMAC token)",
    decision="bypass",
    includes=[{"everyone": {}}])
access_app_autopilot_nomadkaraoke_com = cloudflare.ZeroTrustAccessApplication("access-app-autopilot-nomadkaraoke-com",
    account_id=ACCOUNT_ID,
    app_launcher_visible=True,
    destinations=[{
        "type": "public",
        "uri": "autopilot.nomadkaraoke.com",
    }],
    domain="autopilot.nomadkaraoke.com",
    http_only_cookie_attribute=True,
    name="Autopilot",
    policies=[{"id": policy_fiverrbot_users.id, "precedence": 1}],
    session_duration="730h",
    type="self_hosted")
access_app_autopilot_action_links = cloudflare.ZeroTrustAccessApplication("access-app-autopilot-action-links",
    account_id=ACCOUNT_ID,
    app_launcher_visible=False,
    destinations=[{
        "type": "public",
        "uri": "autopilot.nomadkaraoke.com/a/*",
    }],
    domain="autopilot.nomadkaraoke.com/a/*",
    http_only_cookie_attribute=True,
    name="Autopilot action links (bypass)",
    policies=[{"id": policy_autopilot_action_links_bypass.id, "precedence": 1}],
    session_duration="730h",
    type="self_hosted")
