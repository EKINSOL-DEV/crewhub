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
