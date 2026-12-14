/* CL-341: the setup wizard has ONE primary action per state: the frame's Continue is primary only when it is the thing to press. */
import { describe, expect, it } from "vitest";
import { continueAs } from "./primary";

const ready = { ready: true, missing: [] as string[] };
const notReady = { ready: false, missing: ["lead_not_started"] };

describe("the onboarding frame's Continue", () => {
  it("is absent before the assistant is named, quiet until it answers, primary after; the tutorial's own button leads until a run exists", () => {
    expect(continueAs({ step: "lead", facts: notReady, assistantNamed: false, tutorialRunning: false })).toBe("hidden");
    expect(continueAs({ step: "lead", facts: notReady, assistantNamed: true, tutorialRunning: false })).toBe("secondary");
    expect(continueAs({ step: "lead", facts: ready, assistantNamed: true, tutorialRunning: false })).toBe("primary");
    expect(continueAs({ step: "tutorial", facts: ready, assistantNamed: true, tutorialRunning: false })).toBe("secondary");
    expect(continueAs({ step: "tutorial", facts: ready, assistantNamed: true, tutorialRunning: true })).toBe("primary");
    expect(continueAs({ step: "project", facts: { ready: false, missing: ["no_project"] }, assistantNamed: true, tutorialRunning: false })).toBe("secondary");
    expect(continueAs({ step: "inbox", facts: ready, assistantNamed: true, tutorialRunning: false })).toBe("primary");
  });
});
