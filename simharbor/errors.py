"""Public failures have stable codes. No tracebacks cross the API boundary."""


class Failure(Exception):
    def __init__(self, code, message, exit_code=2, **details):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.details = details

    def public(self):
        return {"code": self.code, "message": str(self), **self.details}


def invalid(field):
    return Failure("INVALID_ARGUMENT", f"Invalid value for {field}.")


def require(condition, field):
    if not condition:
        raise invalid(field)
