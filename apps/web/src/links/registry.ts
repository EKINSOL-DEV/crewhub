import type { LinkTypeOut } from "../api/types";

/* Mirrors links/registry.py: the server serves the types (GET /api/links/types, api/links.ts) and the patterns are compiled
   here. `detectLinks` is a typing-time hint; POST /api/links/detect and the add endpoints are authoritative
   (they also apply the server's canonical() refusals: userinfo, ports, foreign hosts). */

export interface CompiledType {
  type: LinkTypeOut;
  re: RegExp;
}

export interface DetectedLink {
  type: string;
  text: string;
  start: number;
  end: number;
}

export function compileTypes(types: LinkTypeOut[]): CompiledType[] {
  // No `u` flag on purpose: `\w`, `\d` and `\b` stay ASCII, like Python's re.ASCII.
  return types.map((type) => ({ type, re: new RegExp(type.pattern, `g${type.flags}`) }));
}

/** Leftmost match wins; at the same start the higher priority, then the longer match. */
export function detectLinks(text: string, compiled: CompiledType[]): DetectedLink[] {
  const found: { type: string; priority: number; start: number; end: number }[] = [];
  for (const { type, re } of compiled) {
    for (const m of text.matchAll(re)) {
      if (m[0].length === 0) continue;
      found.push({ type: type.id, priority: type.priority, start: m.index, end: m.index + m[0].length });
    }
  }
  found.sort((a, b) => a.start - b.start || b.priority - a.priority || b.end - b.start - (a.end - a.start));
  const out: DetectedLink[] = [];
  let lastEnd = 0;
  for (const f of found) {
    if (f.start < lastEnd) continue;
    out.push({ type: f.type, text: text.slice(f.start, f.end), start: f.start, end: f.end });
    lastEnd = f.end;
  }
  return out;
}

/** The chip template with `{ref}` and `{title}`; without a title only the ref is left. */
export function formatChip(template: string, ref: string, title: string | null | undefined): string {
  if (!title) return ref;
  // Replacer functions: a `$&` or `$1` in a remote title must stay literal text.
  return template.replace("{ref}", () => ref).replace("{title}", () => title);
}
