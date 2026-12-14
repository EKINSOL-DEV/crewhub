/* CL-286 piece C: where a new lead starts. Pure words and commands (no state): the session names the machine reports, the `where` choice and the lines
   composed from them. The web starts nothing: every line here is for the owner to copy or to send himself. `split` is the CLI's own default, so its flag
   is never composed; only `tab` and `space` add `--where`. */
import type { ToolsResponse } from "../../api/toolsTypes";
import { thisComputer } from "../tools/computersModel";

export type Where = "split" | "tab" | "space";
export const WHERE_WORDS: readonly Where[] = ["split", "tab", "space"];

/** The plain-name rule the session fields already use (the first character is a letter or a digit, so a name never starts with a hyphen). */
export const SESSION_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
export const sessionNameOk = (name: string) => SESSION_NAME.test(name.trim());

/** The value of the "Another name" option: it cannot be a session name (it starts with an underscore). */
export const ANOTHER = "_another";

/** The running sessions this computer's report names, each once (CL-768: one computer, `thisComputer`); `null` when it reports no herdr
    session (then the page keeps a plain text field). */
export function runningSessions(tools: ToolsResponse | undefined): string[] | null {
  const here = thisComputer(tools).host;
  if (here === null || here.disabled || !here.herdr || here.herdr.sessions.length === 0) return null;
  return [...new Set(here.herdr.sessions.filter((s) => s.running).map((s) => s.name))];
}

const PLAIN = /^[A-Za-z0-9._-]+$/;
const quote = (value: string) => (PLAIN.test(value) ? value : `'${value.replace(/'/g, `'\\''`)}'`);
const flag = (where: Where) => (where === "split" ? "" : ` --where ${where}`);

/** `crewhub lead new <slug> [--session S] [--where tab|space]` */
export function leadNewCommand(slug: string, session: string, where: Where): string {
  return `crewhub lead new ${quote(slug)}${session ? ` --session ${quote(session)}` : ""}${flag(where)}`;
}

/** `crewhub lead start <name> [--where tab|space]`: the next start of an existing lead. */
export function leadStartCommand(name: string, where: Where): string {
  return `crewhub lead start ${quote(name)}${flag(where)}`;
}

/** The terminal command that makes a session that does not run yet (only a person's terminal does that). */
export const newSessionCommand = (name: string) => `crewhub setup --session ${sessionNameOk(name) ? quote(name.trim()) : "NEW"}`;
