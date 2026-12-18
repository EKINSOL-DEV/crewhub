"""CL-852 (S1): the errors of the hook dispatcher. Nothing here imports the rest of the server."""


class HookRegistrationError(ValueError):
    """A registration the registry refuses. The message names the feature and the hook; the
    start stops on it (the loader, a later slice) and the previous registry stays live.
    `feature_id` is the feature whose registration was refused (set by `Registry.publish`)."""

    feature_id: str | None = None


class HookError(RuntimeError):
    """The dispatcher itself was used wrongly or could not decide (an unknown hook, a project it
    cannot resolve, an isolated hook called without a unit of work). A dispatch that cannot decide
    fails closed: it raises, it never answers "nothing to do"."""


class Refusal(Exception):  # noqa: N818 - a refusal is a decision, not an error
    """A DELIBERATE no from a hook implementation: "this is not allowed", with a short reason
    word. Every other exception from an implementation is a crash (a bug). The dispatcher
    reports the two apart (`classify`) and never decides between them for a call site: what a
    crash of a feature's own guard means is the call site's rule (open question on CL-852)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def classify(exc: BaseException) -> str:
    """`refusal` for a deliberate `Refusal`, `crash` for anything else."""
    return "refusal" if isinstance(exc, Refusal) else "crash"
