"""
Tests for AI-powered credit evaluation service.
"""
from datetime import datetime, timezone

import pytest
from unittest.mock import MagicMock, patch, PropertyMock

import sys
sys.modules.setdefault('google.cloud.firestore', MagicMock())
sys.modules.setdefault('google.cloud.firestore_v1', MagicMock())

from backend.models.user import User


# =============================================================================
# Prompt Building Tests
# =============================================================================


class TestBuildUserPrompt:
    """The prompt goes to a third-party AI, so it must decide on patterns, never on identities."""

    NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)

    def _prompt(self, **over):
        from backend.services.credit_evaluation_service import _build_user_prompt

        args = dict(
            email="wren.finch@example.com",
            grant_type="welcome",
            user_data={
                "email": "wren.finch@example.com",
                "device_fingerprint": "fp-secret-123",
                "signup_ip": "203.0.113.7",
                "credits": 0,
                "total_jobs_created": 0,
                "total_jobs_completed": 0,
                "total_spent": 0,
                "created_at": "2026-12-25 11:00:00+00:00",
            },
            fingerprint_matches=[
                {"email": "juno.vale@example.org", "total_jobs_created": 5, "total_spent": 0,
                 "created_at": "2026-12-22 12:00:00+00:00"},
            ],
            ip_matches=[
                {"email": "juno.vale@example.org", "device_fingerprint": "fp-secret-123",
                 "total_jobs_created": 5, "total_spent": 0, "created_at": "2026-12-22 12:00:00+00:00"},
                {"email": "Wren.Finch+free@example.com", "device_fingerprint": "fp-other-456",
                 "total_jobs_created": 1, "total_spent": 999, "created_at": "2026-12-20 12:00:00+00:00"},
                {"email": "quill@example.net", "device_fingerprint": None,
                 "total_jobs_created": 0, "total_spent": 0, "created_at": None},
            ],
            ip_geo={"status": "success", "country": "United States", "country_code": "US",
                    "city": "Portland", "region": "OR", "isp": "Comcast", "org": "Finch Family LLC",
                    "as_number": "AS7922", "as_name": "COMCAST-7922"},
            recent_signups_ip=3,
            recent_signups_fp=2,
            now=self.NOW,
        )
        args.update(over)
        return _build_user_prompt(**args)

    @pytest.mark.parametrize("private", [
        "wren", "finch", "juno", "vale", "quill", "example", "@",
        "fp-secret", "fp-other", "203.0.113", "Portland", "Comcast", "11:00",
    ])
    def test_nothing_identifying_reaches_the_ai(self, private):
        assert private.lower() not in self._prompt().lower()

    def test_free_text_feedback_is_not_sent(self):
        prompt = self._prompt(
            grant_type="feedback",
            feedback_content={
                "overall_rating": 5,
                "what_went_well": "Call me on 555 0100, it was great",
                "what_could_improve": "",
                "additional_comments": None,
            },
        )
        assert "555" not in prompt and "great" not in prompt
        assert "**Overall rating:** 5/5" in prompt
        assert "**What went well:** 8 words" in prompt
        assert "**What could improve:** left blank" in prompt
        assert "**Additional comments:** left blank" in prompt

    def test_keeps_the_patterns_the_decision_needs(self):
        prompt = self._prompt()
        assert "RED FLAG" in prompt
        assert "**New accounts from same IP:** 3" in prompt
        assert "**New accounts from same fingerprint:** 2" in prompt
        assert "**Account age:** 1 hour" in prompt
        assert "United States" in prompt

    def test_the_same_account_has_one_label_in_both_lists(self):
        prompt = self._prompt()
        by_device, by_ip = prompt.split("## Other Accounts from Same Signup IP")
        assert "Account 1 |" in by_device
        assert "Account 1 | Device: same as this user" in by_ip
        assert "Account 2 | Device: different" in by_ip
        assert "Account 3 | Device: unknown" in by_ip

    def test_flags_a_variant_of_the_same_address(self):
        """wren.finch@ and Wren.Finch+free@ are one person: worked out here, only the answer is sent."""
        line = next(x for x in self._prompt().splitlines() if x.startswith("- Account 2 |"))
        assert "Email: same address written differently" in line
        other = next(x for x in self._prompt().splitlines() if x.startswith("- Account 3 |"))
        assert "Email: unrelated" in other

    def _line_for(self, match_email, created_at="2026-12-25 10:59:18+00:00", signed_in=False, **over):
        prompt = self._prompt(
            fingerprint_matches=[{"email": match_email, "total_jobs_created": 0, "total_spent": 0,
                                  "created_at": created_at, "signed_in": signed_in}], ip_matches=[], **over)
        return next(x for x in prompt.splitlines() if x.startswith("- Account 1 |"))

    @pytest.mark.parametrize("other,relation", [
        ("wren.finch@example.con", "same name, mistyped domain, never signed in"),
        ("wren.finch@exmple.com", "same name, mistyped domain, never signed in"),
        ("wren.finch@another-host.org", "same name at another provider"),
        ("wren.finch2108@example.com", "similar name"),
        ("totally.unrelated@example.com", "unrelated"),
        ("robin.finch@example.com", "unrelated"),  # family: same surname, another first name
        ("wrenfinch@example.com", "similar name"),  # dots only mean nothing at Gmail
    ])
    def test_says_how_the_other_address_relates(self, other, relation):
        assert f"Email: {relation}" in self._line_for(other)

    @pytest.mark.parametrize("other,relation", [
        # A mistyped address can't receive its sign-in code, so an account that signed in is no typo.
        ("wren@mail.com", "same name at another provider"),
        ("wren@ymail.com", "same name at another provider"),
    ])
    def test_an_account_that_signed_in_is_never_a_typo(self, other, relation):
        line = self._line_for(other, email="wren@gmail.com", signed_in=True)
        assert f"Email: {relation}" in line and "mistyped" not in line

    def test_short_domain_typos_count(self):
        assert "mistyped domain" in self._line_for("wren@me.con", email="wren@me.com")

    @pytest.mark.parametrize("email,other", [
        ("wren.finch@gmail.com", "wren.finch@gmial.com"),
        ("wren.finch@gmail.con", "wren.finch@gmail.com"),
    ])
    def test_a_dotted_gmail_typo_counts(self, email, other):
        assert "mistyped domain" in self._line_for(other, email=email)

    def test_gmail_dots_are_the_same_inbox(self):
        assert "same address written differently" in self._line_for("w.ren+x@googlemail.com", email="wren@gmail.com")

    def test_an_outside_testmail_address_is_not_our_staff(self):
        assert "Our own staff account:** no" in self._prompt(email="someone.tag@inbox.testmail.app")

    def test_short_names_are_not_called_similar(self):
        assert "Email: unrelated" in self._line_for("al@example.com", email="alma@example.com")

    @pytest.mark.parametrize("created,gap", [
        ("2026-12-25 10:59:18+00:00", "42 seconds before this user"),
        ("2026-12-25 10:52:00+00:00", "8 minutes before this user"),
        ("2026-12-22 11:00:00+00:00", "3 days before this user"),
        ("2026-12-25 11:00:09+00:00", "9 seconds after this user"),
        ("nonsense", "at an unknown time"),
    ])
    def test_says_how_far_apart_the_accounts_were_made(self, created, gap):
        assert f"Created: {gap}" in self._line_for("quill@example.net", created_at=created)

    def test_our_own_accounts_are_marked(self):
        assert "Our own staff account:** yes" in self._prompt(email="check@nomadkaraoke.com")
        assert "Our own staff account:** no" in self._prompt()
        assert "Our own test account" in self._line_for("x1.abc@inbox.testmail.app")
        # A lookalike domain is not ours.
        assert "Our own staff account:** no" in self._prompt(email="a@notnomadkaraoke.com")

    def test_unknown_device_never_counts_as_the_same_device(self):
        prompt = self._prompt(user_data={"device_fingerprint": None}, fingerprint_matches=[])
        assert "same as this user" not in prompt

    def test_no_correlations(self):
        prompt = self._prompt(fingerprint_matches=[], ip_matches=[], ip_geo=None, user_data={})
        assert prompt.count("None found.") == 2
        assert "**Account age:** unknown" in prompt


# =============================================================================
# Response Parsing Tests
# =============================================================================


class TestParseGeminiResponse:

    def test_parses_grant_decision(self):
        from backend.services.credit_evaluation_service import _parse_gemini_response

        result = _parse_gemini_response('{"decision": "grant", "reasoning": "Clean user", "confidence": 0.95}')
        assert result.decision == "grant"
        assert result.reasoning == "Clean user"
        assert result.confidence == 0.95
        assert result.error is None

    def test_parses_deny_decision(self):
        from backend.services.credit_evaluation_service import _parse_gemini_response

        result = _parse_gemini_response('{"decision": "deny", "reasoning": "Same fingerprint as 3 other accounts", "confidence": 0.9}')
        assert result.decision == "deny"
        assert "fingerprint" in result.reasoning

    def test_handles_markdown_code_fences(self):
        from backend.services.credit_evaluation_service import _parse_gemini_response

        result = _parse_gemini_response('```json\n{"decision": "grant", "reasoning": "OK", "confidence": 0.8}\n```')
        assert result.decision == "grant"

    def test_fails_closed_on_invalid_json(self):
        from backend.services.credit_evaluation_service import _parse_gemini_response

        result = _parse_gemini_response("I think this user is fine")
        assert result.decision == "pending_review"
        assert result.error is not None

    def test_fails_closed_on_unexpected_decision(self):
        from backend.services.credit_evaluation_service import _parse_gemini_response

        result = _parse_gemini_response('{"decision": "maybe", "reasoning": "Unsure", "confidence": 0.5}')
        assert result.decision == "pending_review"  # fail-closed

    def test_fails_closed_on_empty_response(self):
        from backend.services.credit_evaluation_service import _parse_gemini_response

        result = _parse_gemini_response("")
        assert result.decision == "pending_review"
        assert result.error is not None


# =============================================================================
# Evaluation Service Tests
# =============================================================================


class TestCreditEvaluationService:

    @patch('backend.services.credit_evaluation_service.get_settings')
    def test_returns_grant_when_disabled(self, mock_settings):
        mock_settings.return_value = MagicMock(credit_eval_enabled=False)

        from backend.services.credit_evaluation_service import CreditEvaluationService
        service = CreditEvaluationService()
        result = service.evaluate("test@example.com", "welcome")

        assert result.decision == "grant"
        assert "disabled" in result.reasoning

    @patch('backend.services.credit_evaluation_service.get_settings')
    def test_quick_grants_clean_users(self, mock_settings):
        mock_settings.return_value = MagicMock(
            credit_eval_enabled=True,
            credit_eval_model="gemini-3.1-pro-preview",
            google_cloud_project="test",
        )

        from backend.services.credit_evaluation_service import CreditEvaluationService
        service = CreditEvaluationService()

        with patch.object(service, '_collect_signals', return_value={
            "user_data": {"email": "clean@user.com"},
            "fingerprint_matches": [],
            "ip_matches": [],
            "ip_geo": None,
            "recent_signups_ip": 1,
            "recent_signups_fp": 1,
            "user_agent": "Mozilla/5.0",
        }), patch.object(service, '_log_evaluation'):
            result = service.evaluate("clean@user.com", "welcome")

        assert result.decision == "grant"
        assert "clean" in result.reasoning.lower()

    @patch('backend.services.credit_evaluation_service.get_settings')
    def test_calls_gemini_when_correlations_found(self, mock_settings):
        mock_settings.return_value = MagicMock(
            credit_eval_enabled=True,
            credit_eval_model="gemini-3.1-pro-preview",
            google_cloud_project="test",
        )

        from backend.services.credit_evaluation_service import CreditEvaluationService
        service = CreditEvaluationService()

        with patch.object(service, '_collect_signals', return_value={
            "user_data": {"email": "sus@user.com", "device_fingerprint": "fp123", "signup_ip": "1.2.3.4"},
            "fingerprint_matches": [{"email": "other@test.com", "total_jobs_created": 5, "total_spent": 0, "created_at": "2026-03-20"}],
            "ip_matches": [],
            "ip_geo": None,
            "recent_signups_ip": 1,
            "recent_signups_fp": 2,
            "user_agent": None,
        }), patch.object(service, '_call_gemini', return_value='{"decision": "deny", "reasoning": "Same fingerprint", "confidence": 0.9}'), \
             patch.object(service, '_log_evaluation'):
            result = service.evaluate("sus@user.com", "welcome")

        assert result.decision == "deny"

    @patch('backend.services.credit_evaluation_service.get_settings')
    def test_fails_closed_on_gemini_error(self, mock_settings):
        mock_settings.return_value = MagicMock(
            credit_eval_enabled=True,
            credit_eval_model="gemini-3.1-pro-preview",
            google_cloud_project="test",
        )

        from backend.services.credit_evaluation_service import CreditEvaluationService
        service = CreditEvaluationService()

        with patch.object(service, '_collect_signals', side_effect=Exception("Firestore down")), \
             patch.object(service, '_log_evaluation'):
            result = service.evaluate("test@example.com", "welcome")

        assert result.decision == "pending_review"
        assert result.error is not None


# =============================================================================
# Welcome Credit Integration Tests
# =============================================================================


class TestWelcomeCreditsWithEvaluation:

    @patch('backend.services.user_service.get_settings')
    @patch('backend.services.user_service.firestore')
    def test_grants_credits_when_evaluation_approves(self, mock_fs, mock_settings):
        mock_settings.return_value = MagicMock(google_cloud_project='test')
        mock_db = MagicMock()
        mock_fs.Client.return_value = mock_db

        user = User(email="new@user.com", welcome_credits_granted=False)
        user_doc = MagicMock()
        user_doc.exists = True
        user_doc.to_dict.return_value = user.model_dump(mode='json')
        mock_db.collection.return_value.document.return_value.get.return_value = user_doc

        from backend.services.user_service import UserService
        from backend.services.credit_evaluation_service import CreditEvaluation

        service = UserService()

        with patch('backend.services.credit_evaluation_service.get_credit_evaluation_service') as mock_eval:
            mock_eval.return_value.evaluate.return_value = CreditEvaluation(
                decision="grant", reasoning="Clean user", confidence=0.95
            )
            granted, status = service.grant_welcome_credits_if_eligible("new@user.com")

        assert granted is True
        assert status == "granted"

    @patch('backend.services.user_service.get_settings')
    @patch('backend.services.user_service.firestore')
    def test_denies_credits_when_evaluation_rejects(self, mock_fs, mock_settings):
        mock_settings.return_value = MagicMock(google_cloud_project='test')
        mock_db = MagicMock()
        mock_fs.Client.return_value = mock_db

        user = User(email="abuser@test.com", welcome_credits_granted=False)
        user_doc = MagicMock()
        user_doc.exists = True
        user_doc.to_dict.return_value = user.model_dump(mode='json')
        mock_db.collection.return_value.document.return_value.get.return_value = user_doc

        from backend.services.user_service import UserService
        from backend.services.credit_evaluation_service import CreditEvaluation

        service = UserService()

        with patch('backend.services.credit_evaluation_service.get_credit_evaluation_service') as mock_eval, \
             patch('backend.services.email_service.get_email_service') as mock_email:
            mock_eval.return_value.evaluate.return_value = CreditEvaluation(
                decision="deny", reasoning="Same fingerprint as 3 accounts", confidence=0.9
            )
            granted, status = service.grant_welcome_credits_if_eligible("abuser@test.com")

        assert granted is False
        assert status == "denied"
        # Verify rejection email was sent
        mock_email.return_value.send_credit_denied_email.assert_called_once_with("abuser@test.com", "welcome")

    @patch('backend.services.user_service.get_settings')
    @patch('backend.services.user_service.firestore')
    def test_pending_review_when_evaluation_fails(self, mock_fs, mock_settings):
        """Fail-closed: if evaluation crashes, credits are NOT granted, admin notified."""
        mock_settings.return_value = MagicMock(google_cloud_project='test')
        mock_db = MagicMock()
        mock_fs.Client.return_value = mock_db

        user = User(email="new@user.com", welcome_credits_granted=False)
        user_doc = MagicMock()
        user_doc.exists = True
        user_doc.to_dict.return_value = user.model_dump(mode='json')
        mock_db.collection.return_value.document.return_value.get.return_value = user_doc

        from backend.services.user_service import UserService

        service = UserService()

        with patch('backend.services.credit_evaluation_service.get_credit_evaluation_service') as mock_eval, \
             patch('backend.services.email_service.get_email_service') as mock_email:
            mock_eval.return_value.evaluate.side_effect = Exception("Gemini is down")
            granted, status = service.grant_welcome_credits_if_eligible("new@user.com")

        assert granted is False
        assert status == "pending_review"
        # Verify admin review email was sent
        mock_email.return_value.send_credit_review_needed_email.assert_called_once()

    @patch('backend.services.user_service.get_settings')
    @patch('backend.services.user_service.firestore')
    def test_skips_already_granted(self, mock_fs, mock_settings):
        mock_settings.return_value = MagicMock(google_cloud_project='test')
        mock_db = MagicMock()
        mock_fs.Client.return_value = mock_db

        user = User(email="existing@user.com", welcome_credits_granted=True)
        user_doc = MagicMock()
        user_doc.exists = True
        user_doc.to_dict.return_value = user.model_dump(mode='json')
        mock_db.collection.return_value.document.return_value.get.return_value = user_doc

        from backend.services.user_service import UserService
        service = UserService()
        granted, status = service.grant_welcome_credits_if_eligible("existing@user.com")

        assert granted is False
        assert status == "already_granted"
