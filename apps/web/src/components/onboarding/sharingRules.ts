/* CL-347: the desktop app shared over Tailscale. The address rule is the API's (`domain/desktop_sharing.py` HOST_RE): <machine>.<tailnet>.ts.net, lower case, no port, no path.
   `normalizeAddress` only tidies what a person pastes (the https address `tailscale serve` prints, with its scheme, a trailing slash or dot, capitals); the API stays strict. */

const LABEL = "[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?";
export const SHARE_HOST = new RegExp(`^${LABEL}\\.${LABEL}\\.ts\\.net$`);

export function normalizeAddress(raw: string): string {
  let value = raw.trim().toLowerCase();
  value = value.replace(/^https?:\/\//, "");
  const slash = value.indexOf("/");
  if (slash !== -1) value = value.slice(0, slash);
  return value.replace(/\.+$/, "");
}

export function isShareHost(value: string): boolean {
  return SHARE_HOST.test(value);
}

/** The commands behind "Show me how" for the APP: nothing of the checkout's env file or compose. `port` is the app's SHARING port (from GET /api/desktop/sharing), never the port of the window. */
export function desktopTailscaleCommands(port: number) {
  return {
    serve: `tailscale serve --bg --https=443 http://127.0.0.1:${port}`,
    verify: "tailscale serve status",
    off: "tailscale serve --https=443 off",
  };
}

export const TAILSCALE_DOC = "https://tailscale.com/kb/1242/tailscale-serve";

/** The web port from the address this page was opened on, when that is the loopback address; else null. */
export function loopbackPort(location: Pick<Location, "hostname" | "port">): string | null {
  const loopback = location.hostname === "127.0.0.1" || location.hostname === "localhost" || location.hostname === "[::1]";
  return loopback && location.port !== "" ? location.port : null;
}
