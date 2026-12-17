"""
IAM modules for service accounts and role bindings.

Organized by purpose:
- backend_sa: Main karaoke-backend service account
- github_actions_sa: GitHub Actions deployer with Workload Identity Federation
- claude_automation_sa: Claude Code automation service account
- claude_readonly_sa: Claude Code read-only SA (default) and break-glass SA
- autopilot_readonly_sa: Autopilot ops agent read-only SA (secret values: admin-tokens only)
- worker_sas: Service accounts for VMs (flacfetch, encoding, gdrive, runners)
"""

from . import backend_sa
from . import github_actions_sa
from . import claude_automation_sa
from . import claude_readonly_sa
from . import autopilot_readonly_sa
from . import worker_sas

__all__ = [
    "backend_sa",
    "github_actions_sa",
    "claude_automation_sa",
    "claude_readonly_sa",
    "autopilot_readonly_sa",
    "worker_sas",
]
