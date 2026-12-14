/* CL-491 (A2): the help's explainer link. The build variable takes an https address or an in-app ticket road of exactly the shape `/t/<KEY>`;
   CL-705: UNSET (the release build sets none) is the public English video; an EMPTY value (an operator's opt-out) or anything else gives NO link. */
import { expect, it } from "vitest";
import { EXPLAINER_VIDEO_URL, explainerTarget } from "./HelpDialog";

it("takes an https address or an in-app ticket road, unset is the public video, and nothing else gives a link", () => {
  expect(EXPLAINER_VIDEO_URL).toBe("https://crewhub.dev/video/explainer-en.mp4");
  expect(explainerTarget(undefined)).toEqual({ kind: "external", href: EXPLAINER_VIDEO_URL }); // unset: every install has the link
  expect(explainerTarget("")).toBeNull(); // set to nothing: the operator's opt-out, no link
  expect(explainerTarget("https://example.invalid/video")).toEqual({ kind: "external", href: "https://example.invalid/video" });
  expect(explainerTarget("/t/AB-12")).toEqual({ kind: "ticket", to: "/t/AB-12" });
  expect(explainerTarget("/t/AB-12.3")).toEqual({ kind: "ticket", to: "/t/AB-12.3" }); // a subtask key is a ticket key
  for (const other of ["/t/ab-12", "/t/AB-0", "/t/AB-12/edit", "/t/AB-12?x=1", "//evil.invalid/t/AB-12", "/t//AB-12", "/x/AB-12", "http://example.invalid", "javascript:alert(1)", "t/AB-12", "/t/A-1"]) {
    expect(explainerTarget(other)).toBeNull();
  }
});
