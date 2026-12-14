/* One place that turns the raw facts of a lane into the words the agents pages show. */

/** "claude-fable-5-1" → "Fable 5.1", "gpt-6.1-sol" → "Sol 6.1", "claude-haiku-4-5-20251001" → "Haiku 4.5".
    A provider prefix ("anthropic/") is dropped; a context suffix is kept as a distinction: "claude-opus-5-5[1m]" → "Opus 5.5 · 1M".
    A string it cannot read is returned as it came. */
export function shortModel(model: string | null | undefined): string | null {
  if (!model) return null;
  const parts = /^(?:[a-z0-9_.-]+\/)?([^[\]/]+)(?:\[(\d+(?:\.\d+)?[km])\])?$/i.exec(model.trim());
  if (!parts) return model;
  const tokens = parts[1]!.toLowerCase().replace(/^(claude|gpt)-/, "").replace(/-\d{8}$/, "").split("-");
  const words = tokens.filter((token) => /^[a-z][a-z0-9]*$/.test(token));
  const numbers = tokens.filter((token) => /^\d+(\.\d+)?$/.test(token));
  if (!words.length || !numbers.length || words.length + numbers.length !== tokens.length) return model;
  const name = words.map((word) => word[0]!.toUpperCase() + word.slice(1)).join(" ");
  return `${name} ${numbers.join(".")}${parts[2] ? ` · ${parts[2].toUpperCase()}` : ""}`;
}
