"""
Custom exceptions for the karaoke generation backend.

These exceptions are used for structured error handling across the application,
particularly for validation errors and credit checks.
"""


class EmailValidationError(Exception):
    """
    Raised when email validation fails.

    Attributes:
        message: Human-readable error message
        reason: Specific reason for failure (e.g., "disposable", "blocked", "invalid")
    """

    def __init__(self, message: str, reason: str = "invalid"):
        self.message = message
        self.reason = reason
        super().__init__(message)


class IPBlockedError(Exception):
    """
    Raised when a request comes from a blocked IP address.

    Attributes:
        message: Human-readable error message
        ip_address: The blocked IP address (may be partially masked)
    """

    def __init__(self, message: str, ip_address: str = ""):
        self.message = message
        self.ip_address = ip_address
        super().__init__(message)


class InsufficientCreditsError(Exception):
    """
    Raised when a user attempts to create a job without sufficient credits.

    Attributes:
        message: Human-readable error message
        credits_available: Number of credits the user currently has
        credits_required: Number of credits required (always 1 for now)
        error_code: Stable code sent to clients as ``error`` in the 402 body
    """

    error_code = "insufficient_credits"

    def __init__(
        self,
        message: str,
        credits_available: int = 0,
        credits_required: int = 1
    ):
        self.message = message
        self.credits_available = credits_available
        self.credits_required = credits_required
        super().__init__(message)


class NegativeBalanceError(InsufficientCreditsError):
    """
    Raised when the paying customer's credit balance is below zero: a purchase
    was refunded after its credits were spent. They must buy credits before any
    new work starts. Subclasses InsufficientCreditsError so every existing 402
    path (and older clients) handles it.
    """

    error_code = "negative_credit_balance"

    def __init__(self, credits_available: int, credits_required: int = 1):
        super().__init__(
            message=f"Credit balance is below zero ({credits_available}) after a refund.",
            credits_available=credits_available,
            credits_required=credits_required,
        )


class InvalidStateTransitionError(Exception):
    """
    Raised when an invalid job state transition is attempted.

    This exception is raised by JobManager.transition_to_state() when the
    requested transition is not allowed by the state machine defined in
    STATE_TRANSITIONS.

    Example: Trying to transition from PENDING to GENERATING_SCREENS is invalid
    because PENDING can only transition to DOWNLOADING, SEARCHING_AUDIO, FAILED,
    or CANCELLED.

    Attributes:
        message: Human-readable error message
        job_id: The job ID that failed to transition
        from_status: Current status of the job
        to_status: Attempted target status
        valid_transitions: List of valid transitions from current status
    """

    def __init__(
        self,
        message: str,
        job_id: str = "",
        from_status: str = "",
        to_status: str = "",
        valid_transitions: list = None
    ):
        self.message = message
        self.job_id = job_id
        self.from_status = from_status
        self.to_status = to_status
        self.valid_transitions = valid_transitions or []
        super().__init__(message)
