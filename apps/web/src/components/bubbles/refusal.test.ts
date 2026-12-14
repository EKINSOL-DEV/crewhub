/* CL-352: where the refusal of the waiting-requests list is said: owner_only only in the chat with the crewhub lead (and the lead hand-off), owner_unavailable in every chat. */
import { describe, expect, it } from "vitest";
import { ApiError } from "../../api/client";
import { refusalShownInChat } from "../../api/dm";

describe("the refusal sentence of the waiting requests", () => {
  it("stands for owner_only only in the crewhub lead's chat, for owner_unavailable in every chat, and for any other error nowhere", () => {
    const ownerOnly = new ApiError(403, "owner_only", "Only the owner can do this");
    const unavailable = new ApiError(409, "owner_unavailable", "no owner", { reason: "owner_disabled" });
    expect(refusalShownInChat(ownerOnly, true)).toBe(true);
    expect(refusalShownInChat(ownerOnly, false)).toBe(false);
    expect(refusalShownInChat(unavailable, true)).toBe(true);
    expect(refusalShownInChat(unavailable, false)).toBe(true);
    expect(refusalShownInChat(new ApiError(500, "internal_error", "x"), true)).toBe(false);
    expect(refusalShownInChat(null, true)).toBe(false);
  });
});
