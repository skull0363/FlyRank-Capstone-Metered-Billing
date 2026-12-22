class BillingError(Exception):
    """A request we refuse on purpose, with a machine-readable code."""

    def __init__(self, status_code: int, code: str, message: str,
                 details: dict | None = None, headers: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.headers = headers or {}

    def to_body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, **self.details}}
