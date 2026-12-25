"""
AI-powered credit evaluation service.

Evaluates whether to grant free credits (welcome or feedback) by collecting
abuse signals and asking Gemini for a grant/deny decision. Fail-CLOSED: if
the AI call fails for any reason, the decision becomes "pending_review" (no
credits auto-granted; an admin is notified to decide manually).
"""
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Optional

from backend.config import get_settings
from backend.utils.test_data import is_internal_email, is_internal_or_test_email

logger = logging.getLogger(__name__)

CREDIT_EVALUATIONS_COLLECTION = "credit_evaluations"


@dataclass
class CreditEvaluation:
    """Result of an AI credit evaluation."""
    decision: str  # "grant" or "deny"
    reasoning: str
    confidence: float
    error: Optional[str] = None  # Set if evaluation failed (decision defaults to "pending_review")
    signals: Optional[dict] = None  # Collected abuse signals (for admin review emails)


SYSTEM_PROMPT = """You are an anti-abuse evaluator for Nomad Karaoke, a web service that creates professional karaoke videos. Each job costs the service real money in API credits and cloud compute.

New users get 1 free welcome credit to try the service. Users who complete 2 jobs and submit feedback get 1 more credit. Some users abuse this by creating multiple accounts to get unlimited free karaoke generation.

Your job: Given the signals below, decide whether to GRANT or DENY free credits to this user.

## Decision Guidelines

**DENY if any of these are true:**
- The user's device fingerprint matches other accounts (strong signal of multi-accounting)
- The user's signup IP matches other accounts AND those accounts also have suspicious patterns (e.g., no spend and made seconds or minutes apart, or the same or a similar email name)
- There's a clear pattern of account creation from the same device/network to farm free credits

**GRANT if:**
- It is one of our own staff accounts
- The other account has the same name with a mistyped domain, never signed in, and has no jobs: that is a real person correcting a typo at sign-up, even though the device matches
- This appears to be a genuine new user with no suspicious correlations
- The IP match is explainable (e.g., different fingerprints suggest different actual users on a shared network like a school or office)
- There's insufficient evidence to confidently flag abuse

**When in doubt, GRANT.** False positives (blocking real users) are worse than false negatives (letting an occasional abuser through). We'd rather lose a few dollars than alienate a real customer.

## Response Format

Respond with ONLY a JSON object, no other text:
{"decision": "grant" or "deny", "reasoning": "Brief explanation", "confidence": 0.0 to 1.0}
"""


def _canonical_email(email: Optional[str]) -> str:
    """The address without what people vary to sign up twice (case, +tag, and Gmail's meaningless dots)."""
    local, _, domain = (email or "").strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}" if local else ""


def _email_relation(email: Optional[str], other: Optional[str], other_signed_in: bool) -> str:
    """How another account's address relates to this user's, in words that reveal neither.

    "Mistyped domain" needs an account that never signed in: a mistyped address can't receive
    its sign-in code, whereas x@mail.com and x@gmail.com may both be working inboxes.
    """
    if _canonical_email(email) and _canonical_email(email) == _canonical_email(other):
        return "same address written differently"
    local, _, domain = _canonical_email(email).rpartition("@")
    other_local, _, other_domain = _canonical_email(other).rpartition("@")
    if not local or not other_local:
        return "unrelated"
    # Without dots on both sides: _canonical_email strips them for Gmail but not for a mistyped "gmial.com".
    a, b = sorted((local.replace(".", ""), other_local.replace(".", "")), key=len)
    if a == b and domain != other_domain:
        looks_mistyped = SequenceMatcher(None, domain, other_domain).ratio() >= 0.8
        if looks_mistyped and not other_signed_in:
            return "same name, mistyped domain, never signed in"
        return "same name at another provider"
    # Variants of one name (wren.finch / wrenfinch2), not merely alike: family share surnames.
    if len(a) >= 5 and b.startswith(a):
        return "similar name"
    return "unrelated"


def _parse_time(value) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _duration(seconds: float) -> str:
    """A rounded-down duration in its largest sensible unit, e.g. "42 seconds" or "3 days"."""
    seconds = max(0, int(seconds))
    for size, unit, limit in ((1, "second", 60), (60, "minute", 3600), (3600, "hour", 172800)):
        if seconds < limit:
            break
    else:
        size, unit = 86400, "day"
    value = seconds // size
    return f"{value} {unit}{'' if value == 1 else 's'}"


def _age(created_at, now: datetime) -> str:
    """How long ago an account was made, never the exact time. "unknown" if it can't be read."""
    created = _parse_time(created_at)
    return _duration((now - created).total_seconds()) if created else "unknown"


def _gap(created_at, user_created_at) -> str:
    """When another account was made, relative to this user's."""
    other, user = _parse_time(created_at), _parse_time(user_created_at)
    if not other or not user:
        return "at an unknown time"
    delta = (user - other).total_seconds()
    return f"{_duration(abs(delta))} {'before' if delta >= 0 else 'after'} this user"


def _word_count(text: Optional[str]) -> str:
    n = len((text or "").split())
    return f"{n} word{'' if n == 1 else 's'}" if n else "left blank"


def _build_user_prompt(
    email: str,
    grant_type: str,
    user_data: dict,
    fingerprint_matches: list,
    ip_matches: list,
    ip_geo: Optional[dict],
    recent_signups_ip: int,
    recent_signups_fp: int,
    feedback_content: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> str:
    """Build the user prompt from the abuse signals, without personal data.

    The prompt goes to a third-party AI (App Store guideline 5.1.2(i)), so emails, IP
    addresses, device fingerprints, user agents, city, internet provider and feedback text stay
    here. Whatever they would tell the model is worked out in this function and sent as
    counts, ages and "same / different" facts; other accounts are "Account 1", "Account 2".
    Admins still get the raw signals (``CreditEvaluation.signals``), and the audit log keeps the
    user's own IP and fingerprint, which find the matched accounts again.
    """
    now = now or datetime.now(timezone.utc)
    device = user_data.get("device_fingerprint")
    labels: dict = {}

    def describe(match: dict, same_device: Optional[str] = None) -> str:
        label = labels.setdefault(match.get("email"), f"Account {len(labels) + 1}")
        parts = [label]
        if same_device:
            parts.append(f"Device: {same_device}")
        parts.append(f"Email: {_email_relation(email, match.get('email'), bool(match.get('signed_in')))}")
        if is_internal_or_test_email(match.get("email") or ""):
            parts.append("Our own test account")
        parts += [
            f"Jobs: {match.get('total_jobs_created', 0)}",
            f"Spent: ${match.get('total_spent', 0) / 100:.2f}",
            f"Created: {_gap(match.get('created_at'), user_data.get('created_at'))}",
        ]
        return "- " + " | ".join(parts)

    def compare_device(match: dict) -> str:
        other = match.get("device_fingerprint")
        if not device or not other:
            return "unknown"
        return "same as this user" if other == device else "different"

    lines = [
        "## Credit Grant Request",
        f"- **Grant type:** {grant_type} credits",
        f"- **Our own staff account:** {'yes' if is_internal_email(email) else 'no'}",
        f"- **Account age:** {_age(user_data.get('created_at'), now)}",
        f"- **Jobs created:** {user_data.get('total_jobs_created', 0)}",
        f"- **Jobs completed:** {user_data.get('total_jobs_completed', 0)}",
        f"- **Total spent (real money):** ${user_data.get('total_spent', 0) / 100:.2f}",
        f"- **Current credits:** {user_data.get('credits', 0)}",
        "",
    ]

    if ip_geo and ip_geo.get("status") == "success":
        lines.extend([
            "## Network",
            f"- **Country:** {ip_geo.get('country', 'unknown')}",
            "",
        ])

    lines.extend([
        "## Recent Signup Patterns (last 24 hours)",
        f"- **New accounts from same IP:** {recent_signups_ip}",
        f"- **New accounts from same fingerprint:** {recent_signups_fp}",
        "",
    ])

    if fingerprint_matches:
        lines.append("## Other Accounts with Same Device Fingerprint (RED FLAG)")
        lines.extend(describe(m) for m in fingerprint_matches)
        lines.append("")
    else:
        lines.extend(["## Other Accounts with Same Device Fingerprint", "None found.", ""])

    if ip_matches:
        lines.append("## Other Accounts from Same Signup IP")
        lines.extend(describe(m, compare_device(m)) for m in ip_matches)
        lines.append("")
    else:
        lines.extend(["## Other Accounts from Same Signup IP", "None found.", ""])

    if feedback_content:
        lines.extend([
            "## Feedback Submitted",
            f"- **Overall rating:** {feedback_content.get('overall_rating', '?')}/5",
            f"- **What went well:** {_word_count(feedback_content.get('what_went_well'))}",
            f"- **What could improve:** {_word_count(feedback_content.get('what_could_improve'))}",
            f"- **Additional comments:** {_word_count(feedback_content.get('additional_comments'))}",
            "",
        ])

    lines.append("Based on these signals, should we GRANT or DENY free credits to this user?")
    return "\n".join(lines)


def _parse_gemini_response(response_text: str) -> CreditEvaluation:
    """Parse Gemini's JSON response into a CreditEvaluation."""
    try:
        # Strip markdown code fences if present
        text = response_text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text.rsplit("```", 1)[0]
        text = text.strip()
        if text.startswith("json"):
            text = text[4:].strip()

        data = json.loads(text)
        decision = data.get("decision", "").lower()
        if decision not in ("grant", "deny"):
            decision = "pending_review"  # fail-closed: unknown decision → manual review

        return CreditEvaluation(
            decision=decision,
            reasoning=str(data.get("reasoning", "No reasoning provided")),
            confidence=float(data.get("confidence", 0.5)),
        )
    except (json.JSONDecodeError, ValueError, TypeError) as e:
        logger.warning(f"Failed to parse Gemini response: {e}. Response: {response_text[:200]}")
        return CreditEvaluation(
            decision="pending_review",
            reasoning="Failed to parse AI response — pending manual review",
            confidence=0.0,
            error=f"Parse error: {e}",
        )


class CreditEvaluationService:
    """Evaluates credit grant requests using Gemini AI."""

    def __init__(self):
        self.settings = get_settings()

    def _collect_signals(self, email: str) -> dict:
        """Collect all abuse signals for evaluation."""
        from backend.services.user_service import get_user_service
        from backend.services.ip_geolocation_service import get_ip_geolocation_service

        user_service = get_user_service()
        user = user_service.get_user(email)

        if not user:
            return {
                "user_data": {},
                "fingerprint_matches": [],
                "ip_matches": [],
                "ip_geo": None,
                "recent_signups_ip": 0,
                "recent_signups_fp": 0,
                "user_agent": None,
            }

        user_data = {
            "email": user.email,
            "device_fingerprint": user.device_fingerprint,
            "signup_ip": user.signup_ip,
            "credits": user.credits,
            "total_jobs_created": user.total_jobs_created,
            "total_jobs_completed": user.total_jobs_completed,
            "total_spent": user.total_spent,
            "created_at": str(user.created_at),
        }

        # Find other accounts with same fingerprint
        fingerprint_matches = []
        if user.device_fingerprint:
            fp_users = user_service.find_users_by_fingerprint(user.device_fingerprint)
            fingerprint_matches = [
                {
                    "email": u.email,
                    "total_jobs_created": u.total_jobs_created,
                    "total_spent": u.total_spent,
                    "created_at": str(u.created_at),
                    "signed_in": bool(u.last_login_at),
                }
                for u in fp_users if u.email != email
            ]

        # Find other accounts from same IP
        ip_matches = []
        if user.signup_ip:
            ip_users = user_service.find_users_by_signup_ip(user.signup_ip)
            ip_matches = [
                {
                    "email": u.email,
                    "device_fingerprint": u.device_fingerprint,
                    "total_jobs_created": u.total_jobs_created,
                    "total_spent": u.total_spent,
                    "created_at": str(u.created_at),
                    "signed_in": bool(u.last_login_at),
                }
                for u in ip_users if u.email != email
            ]

        # IP geolocation
        ip_geo = None
        if user.signup_ip:
            try:
                geo_service = get_ip_geolocation_service()
                ip_geo = geo_service.lookup_ip(user.signup_ip)
            except Exception:
                pass

        # Recent signup counts
        recent_signups_ip = 0
        recent_signups_fp = 0
        if user.signup_ip:
            recent_signups_ip = user_service.count_recent_signups_from_ip(user.signup_ip)
        if user.device_fingerprint:
            recent_signups_fp = user_service.count_recent_signups_from_fingerprint(user.device_fingerprint)

        # User agent from latest session
        user_agent = None
        try:
            from google.cloud.firestore_v1 import FieldFilter
            from google.cloud import firestore as fs
            sessions = (
                user_service.db.collection("sessions")
                .where(filter=FieldFilter("user_email", "==", email))
                .order_by("created_at", direction=fs.Query.DESCENDING)
                .limit(1)
                .stream()
            )
            for session_doc in sessions:
                user_agent = session_doc.to_dict().get("user_agent")
        except Exception:
            pass

        return {
            "user_data": user_data,
            "fingerprint_matches": fingerprint_matches,
            "ip_matches": ip_matches,
            "ip_geo": ip_geo,
            "recent_signups_ip": recent_signups_ip,
            "recent_signups_fp": recent_signups_fp,
            "user_agent": user_agent,
        }

    def _call_gemini(self, prompt: str) -> str:
        """Call Gemini and return the response text."""
        from google import genai

        from backend.services.gemini_client import get_genai_client

        client = get_genai_client(timeout_ms=60_000)
        response = client.models.generate_content(
            model=self.settings.credit_eval_model,
            contents=prompt,
            config=genai.types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                # Grant/deny classification over a short signal list: low
                # thinking is ample (Gemini 3 Flash defaults to high).
                thinking_config=genai.types.ThinkingConfig(thinking_level="low"),
            ),
        )
        return response.text

    def _log_evaluation(
        self,
        email: str,
        grant_type: str,
        evaluation: CreditEvaluation,
        signals: dict,
    ):
        """Log the evaluation decision to Firestore for audit trail."""
        try:
            from google.cloud import firestore as fs
            db = fs.Client(project=self.settings.google_cloud_project)
            doc_id = str(uuid.uuid4())
            db.collection(CREDIT_EVALUATIONS_COLLECTION).document(doc_id).set({
                "id": doc_id,
                "email": email,
                "grant_type": grant_type,
                "decision": evaluation.decision,
                "reasoning": evaluation.reasoning,
                "confidence": evaluation.confidence,
                "error": evaluation.error,
                "model": self.settings.credit_eval_model,
                "signals_snapshot": {
                    "fingerprint_match_count": len(signals.get("fingerprint_matches", [])),
                    "ip_match_count": len(signals.get("ip_matches", [])),
                    "recent_signups_ip": signals.get("recent_signups_ip", 0),
                    "recent_signups_fp": signals.get("recent_signups_fp", 0),
                    "user_ip": signals.get("user_data", {}).get("signup_ip"),
                    "user_fingerprint": signals.get("user_data", {}).get("device_fingerprint"),
                },
                "evaluated_at": datetime.now(timezone.utc).isoformat(),
            })
        except Exception:
            logger.exception(f"Failed to log credit evaluation for {email}")

    def evaluate(
        self,
        email: str,
        grant_type: str,
        feedback_content: Optional[dict] = None,
    ) -> CreditEvaluation:
        """
        Evaluate whether to grant free credits.

        Args:
            email: User's email
            grant_type: "welcome" or "feedback"
            feedback_content: Feedback form data (for feedback grants only)

        Returns:
            CreditEvaluation with decision, reasoning, confidence.
            Fail-closed: returns "pending_review" on any error (admin notified).
        """
        if not self.settings.credit_eval_enabled:
            return CreditEvaluation(
                decision="grant",
                reasoning="Credit evaluation disabled — auto-granting",
                confidence=1.0,
            )

        try:
            # Collect signals
            signals = self._collect_signals(email)

            # Quick-grant: if no correlations found at all, skip AI call
            if (
                not signals["fingerprint_matches"]
                and not signals["ip_matches"]
                and signals["recent_signups_ip"] <= 1
                and signals["recent_signups_fp"] <= 1
            ):
                evaluation = CreditEvaluation(
                    decision="grant",
                    reasoning="No suspicious correlations found — clean user",
                    confidence=1.0,
                    signals=signals,
                )
                self._log_evaluation(email, grant_type, evaluation, signals)
                return evaluation

            # Build prompt and call Gemini
            prompt = _build_user_prompt(
                email=email,
                grant_type=grant_type,
                user_data=signals["user_data"],
                fingerprint_matches=signals["fingerprint_matches"],
                ip_matches=signals["ip_matches"],
                ip_geo=signals["ip_geo"],
                recent_signups_ip=signals["recent_signups_ip"],
                recent_signups_fp=signals["recent_signups_fp"],
                feedback_content=feedback_content,
            )

            try:
                response_text = self._call_gemini(prompt)
            except Exception as gemini_exc:
                from backend.services.gemini_client import note_gemini_failure

                note_gemini_failure("credit_evaluation", gemini_exc)
                raise
            evaluation = _parse_gemini_response(response_text)
            evaluation.signals = signals

            self._log_evaluation(email, grant_type, evaluation, signals)
            logger.info(
                f"Credit evaluation for {email} ({grant_type}): "
                f"{evaluation.decision} (confidence={evaluation.confidence:.2f})"
            )
            return evaluation

        except Exception as e:
            logger.exception(f"Credit evaluation failed for {email} — pending manual review (fail-closed)")
            # Include whatever signals were collected before the failure
            collected_signals = locals().get("signals")
            evaluation = CreditEvaluation(
                decision="pending_review",
                reasoning="Evaluation failed — pending manual review",
                confidence=0.0,
                error=str(e),
                signals=collected_signals,
            )
            try:
                self._log_evaluation(email, grant_type, evaluation, collected_signals or {})
            except Exception:
                pass
            return evaluation


_service_instance: Optional[CreditEvaluationService] = None


def get_credit_evaluation_service() -> CreditEvaluationService:
    """Get or create the singleton credit evaluation service."""
    global _service_instance
    if _service_instance is None:
        _service_instance = CreditEvaluationService()
    return _service_instance
