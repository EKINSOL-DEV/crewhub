import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import { RESERVED_IDS, fromHash, setupFailure } from "./setupRules";

const CODE = `chs_${"A1_-".repeat(11).slice(0, 43)}`;

describe("the setup code handed over by the desktop app", () => {
  it("takes a well-formed code and an optional owner id from the fragment", () => {
    expect(fromHash(`#code=${CODE}`)).toEqual({ code: CODE, id: "" });
    expect(fromHash(`#code=${CODE}&id=owner`)).toEqual({ code: CODE, id: "" }); // the placeholder is never offered
  });
  it("ignores everything else", () => {
    expect(fromHash("")).toBeNull();
    expect(fromHash("#code=chs_short")).toBeNull();
    expect(fromHash(`#code=${CODE}&id=Admin`)).toBeNull();
    expect(fromHash(`#code=${CODE}&x=1`)).toBeNull();
    expect(fromHash(`#other=${CODE}`)).toBeNull();
  });
});

describe("CL-752: the built-in owner id names no one", () => {
  it("is a reserved id of the form, and a server whose configuration names no owner has its own message", () => {
    expect(RESERVED_IDS).toContain("owner-unset");
    expect(setupFailure(new ApiError(400, "validation_error", "x", { field: "id", reason: "owner_unset" }))).toBe("owner_unset");
    expect(setupFailure(new ApiError(400, "validation_error", "x", { field: "id", reason: "owner", expected: "ada" }))).toBe("validation"); // the page reads `owner` first, as before
    expect(setupFailure(new ApiError(400, "validation_error", "x", null))).toBe("validation");
  });
});
