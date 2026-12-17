"""Nomad Karaoke Cloudflare account. Each module declares its resources on import."""
import access  # noqa: F401
import dns  # noqa: F401
import email_routing  # noqa: F401
import pages_workers  # noqa: F401
import rulesets  # noqa: F401
import tunnels  # noqa: F401
import zones  # noqa: F401

import pulumi

# Autopilot (workspace docs/AUTOPILOT.md): the approval server checks the Access JWT against this
# AUD tag; the tunnel token goes to the build host's ~/.config/autopilot/tunnel-token (mode 600).
pulumi.export("autopilot_access_aud", access.access_app_autopilot_nomadkaraoke_com.aud)
pulumi.export("autopilot_tunnel_id", tunnels.tunnel_nomad_autopilot.id)
pulumi.export("autopilot_tunnel_token", tunnels.tunnel_nomad_autopilot_token)
