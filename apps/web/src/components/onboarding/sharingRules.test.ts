import { describe, expect, it } from "vitest";
import { desktopTailscaleCommands, isShareHost, normalizeAddress } from "./sharingRules";

describe("the desktop app's Tailscale address (CL-347)", () => {
  it("tidies what a person pastes and keeps the API's one fixed shape", () => {
    expect(normalizeAddress("  HTTPS://Mac.Tail1234.ts.net/  ")).toBe("mac.tail1234.ts.net");
    expect(normalizeAddress("mac.tail1234.ts.net.")).toBe("mac.tail1234.ts.net");
    expect(isShareHost("mac.tail1234.ts.net")).toBe(true);
    expect(isShareHost("mac.tail1234.ts.net/x")).toBe(false); // the API takes no path; only a pasted address is tidied
    for (const bad of ["", "evil.com", "*.ts.net", "a.ts.net", "mac.tail1234.ts.net:443", "a.b.c.ts.net", "-a.b.ts.net", "127.0.0.1"]) {
      expect(isShareHost(normalizeAddress(bad)), bad).toBe(false);
    }
  });
  it("gives the app's commands only: serve at the sharing port, check, undo; no env file, no compose", () => {
    const c = desktopTailscaleCommands(8092); // the SHARING port (the app's port + 1), not the window's
    expect(c.serve).toBe("tailscale serve --bg --https=443 http://127.0.0.1:8092");
    expect(JSON.stringify(c)).not.toMatch(/env|compose|docker|chl_/i);
    expect(c.off).toBe("tailscale serve --https=443 off");
  });
});
