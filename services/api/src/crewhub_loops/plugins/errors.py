from contextvars import ContextVar

# CL-859 R1a: while a plugin's `register(ctx)` runs (`hook_load.collect`), every `PluginError`
# core makes
# (a refusal of the registration: a timer under the minimum, a command it did not declare, a
# host it did not name, a database name used too early) is recorded here WHEN IT IS MADE, so a
# built-in's own code cannot hide it by catching it and raising something else: the refusal still
# stops the start. A plugin raises its own errors, never a `PluginError`.
REFUSALS: "ContextVar[list[PluginError] | None]" = ContextVar("plugin_refusals", default=None)


class PluginError(Exception):
    """A plugin that cannot be installed or started: the message is ONE plain sentence for the
    person who deploys (it stops the start of the API, naming the plugin).

    `reason` is a fixed word set by our own code (`missing_manifest`, `invalid_manifest`,
    `prefix_overlap`, `import_failed`, ...; `refused` when nothing more specific was set) and
    `plugin` the plugin's folder name when it is known: the log carries these two and the class,
    never the sentence (CL-450: a migration error embeds the text of the error behind it)."""

    def __init__(self, message: str, *, reason: str = "refused", plugin: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.plugin = plugin
        seen = REFUSALS.get()
        if seen is not None:
            seen.append(self)


class CoreRefusal(PluginError):  # noqa: N818 - a refusal is a decision, as CommandRefused
    """CL-859 R1a: a refusal raised by CORE's own `ctx` code (a safety refusal of the registration
    itself, such as a database name used while `register(ctx)` runs). It is told apart by this TYPE,
    never by its reason text: it stays FATAL even for a bundled built-in. A plugin cannot construct
    it through the SDK; code that imports this module on purpose could forge one, which only makes a
    failure fatal."""


class PluginOwnFailure(PluginError):  # noqa: N818 - names a phase of a failure, not an error type
    """CL-859 R1a: what the LOADER makes of an exception the plugin's OWN code raised, at exactly
    two places: while its module is imported (`_load_module`) and while its `register(ctx)` runs
    (`hook_load.collect`). The class says WHERE it happened (a phase the loader controls), so the
    loader can isolate a bundled built-in that failed there and no other. It is a `PluginError` with
    the same reason, plugin and sentence as before: everything else that catches `PluginError` sees
    no difference."""
