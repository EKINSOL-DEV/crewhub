/* CL-334 (the owner, the desktop app's setup step 2): in the desktop app the step has its own command line (and no mac.env line anywhere), the "is running" card shows only once the assistant
   answered, and what is missing is not repeated inside the step. */
import { describe, expect, it } from "vitest";
import { leadStepShows } from "./leadFacts";

const base = { started: false, ready: false, missing: ["no_lead_key", "lead_not_started", "dispatch_gated"], snapshotMissing: false, isDesktop: true, gone: false };

describe("the assistant step", () => {
  it("in the desktop app has its own command line, no running card before it answered, and no running card", () => {
    const before = leadStepShows(base);
    expect(before.commandLineKey).toBe("onboarding.lead.cli.app");
    expect(before.runningCard).toBe(false);
    expect(leadStepShows({ ...base, started: true, missing: ["dispatch_gated"] }).runningCard).toBe(true);
    expect(leadStepShows({ ...base, isDesktop: false }).commandLineKey).toBeNull();
  });
});
