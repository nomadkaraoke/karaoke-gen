"""
Autopilot read-only service account.

Autopilot (Nomad Karaoke's autonomous ops agent, see the workspace repo's
docs/AUTOPILOT.md) runs on the build host and needs to read production state
(logs, Firestore, BigQuery, GCS, Cloud Run, Compute) to triage incidents.

Unlike claude-readonly, this SA can NOT read every secret's value: it gets
secret metadata project-wide (roles/secretmanager.viewer) and secretAccessor on
the `admin-tokens` secret only. Its key is created by hand (like claude-readonly)
and lives only on the build host, never in Pulumi state.
"""

import pulumi_gcp as gcp
from pulumi_gcp import serviceaccount

from config import PROJECT_ID

# Secrets whose VALUES Autopilot may read. Keep this list minimal.
AUTOPILOT_ACCESSIBLE_SECRETS = ["admin-tokens"]

AUTOPILOT_PROJECT_ROLES = {
    "viewer": "roles/viewer",
    "logging_viewer": "roles/logging.viewer",
    "firestore_viewer": "roles/datastore.viewer",
    "bigquery_data_viewer": "roles/bigquery.dataViewer",
    "bigquery_job_user": "roles/bigquery.jobUser",
    "storage_viewer": "roles/storage.objectViewer",
    "run_viewer": "roles/run.viewer",
    "compute_viewer": "roles/compute.viewer",
    # Secret metadata only (names, versions), not values.
    "secretmanager_viewer": "roles/secretmanager.viewer",
}


def create_autopilot_readonly_service_account() -> serviceaccount.Account:
    """Create the read-only service account used by Autopilot on the build host."""
    return serviceaccount.Account(
        "autopilot-readonly-sa",
        account_id="autopilot-readonly",
        display_name="Autopilot read-only",
        description="Read-only SA for the Autopilot ops agent; secret values only for admin-tokens",
    )


def grant_autopilot_readonly_permissions(
    service_account: serviceaccount.Account,
) -> dict:
    """Grant read-only project roles plus accessor on the allowed secrets only."""
    member = service_account.email.apply(lambda email: f"serviceAccount:{email}")
    bindings = {}

    for key, role in AUTOPILOT_PROJECT_ROLES.items():
        bindings[key] = gcp.projects.IAMMember(
            f"autopilot-readonly-{key.replace('_', '-')}",
            project=PROJECT_ID,
            role=role,
            member=member,
        )

    for secret in AUTOPILOT_ACCESSIBLE_SECRETS:
        bindings[f"secret_accessor_{secret}"] = gcp.secretmanager.SecretIamMember(
            f"autopilot-readonly-{secret}-accessor",
            project=PROJECT_ID,
            secret_id=secret,
            role="roles/secretmanager.secretAccessor",
            member=member,
        )

    return bindings
