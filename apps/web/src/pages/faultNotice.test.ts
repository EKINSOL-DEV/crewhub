import { describe, expect, it } from "vitest";
import { ApiError, failureKey, faultOf } from "../api/client";
import { refusalText, startRefusal } from "../api/desktopAssistant";
import { createFailure } from "../components/settings/projects/wizard";
import { setupFailure } from "./setupRules";

describe("after a fault a form says that nothing was saved only when the server said so", () => {
  it("in the first setup and in the project wizard", () => {
    const nothing = new ApiError(500, "fault_nothing_saved", "x");
    for (const doubt of [new ApiError(500, "fault_maybe_saved", "x"), new ApiError(500, "internal_error", "x"), new ApiError(502, "internal_error", "x"), new Error("x")]) {
      expect([faultOf(doubt), setupFailure(doubt), createFailure(doubt).kind]).toEqual(["fault_maybe_saved", "fault_maybe_saved", "fault_maybe_saved"]);
    }
    expect([setupFailure(nothing), createFailure(nothing).kind]).toEqual(["fault_nothing_saved", "fault_nothing_saved"]);
    expect(createFailure(new ApiError(0, "network", "x")).kind).toBe("fault_maybe_saved"); // the answer was lost, perhaps not the change
    const refused = new ApiError(409, "conflict", "x");
    expect([setupFailure(refused), createFailure(refused).kind]).toEqual(["other", "other"]);
  });

  it("on every page that makes or saves something and has a sentence of its own for a refusal", () => {
    const shown = (error: unknown) => [failureKey(error, "own.failed"), refusalText(startRefusal(error), "own", (key) => key)];
    expect(shown(new ApiError(0, "network", "x"))).toEqual(["error.fault_maybe_saved", "error.fault_maybe_saved"]);
    expect(shown(new ApiError(500, "fault_nothing_saved", "x"))).toEqual(["error.fault_nothing_saved", "error.fault_nothing_saved"]);
    expect(shown(new ApiError(403, "forbidden", "x"))).toEqual(["own.failed", "own.failed"]);
  });
});
