import { expect, test } from "vitest";
import type { IntakeProjectOut } from "../api/types";
import { intakePath, targetFor, visibleProjects } from "./navigation";

const viewer = { kind: "user", id: "reader", role: "member", restricted: false } as const;
const project: IntakeProjectOut = {
  projectId: "P", active: true, slug: "design", name: "Design", pages: ["requests", "inbox", "visibility", "policies", "prompts", "notices"],
  reviewTargets: ["second"], reviewKeys: { second: "DE-2" }, waiting: 1, classified: 0, held: 0, secondPersonMissing: false, choose: true, standstill: null, unmarked: null, classes: { copy: "allow" }, canSubmit: true, canReply: true, canClassify: true, canDecline: true, destinations: ["planned"],
};
const data = { personId: viewer.id, restricted: false, projects: [project], notices: [] };

test("only the current person can see the directory for their session type", () => {
  expect(visibleProjects({ ...viewer, id: "later" }, data)).toEqual([]);
  expect(visibleProjects({ ...viewer, kind: "agent" }, data)).toEqual([]);
  expect(visibleProjects({ ...viewer, restricted: true }, data)).toEqual([]);
  expect(visibleProjects(viewer, { ...data, restricted: true })).toEqual([]);
});

test("restricted requesters have only their own project requests and no review links", () => {
  const personal = visibleProjects({ ...viewer, restricted: true }, {
    ...data, restricted: true, projects: [project, { ...project, pages: ["inbox"] }],
  });
  expect(personal).toEqual([{ ...project, pages: ["requests"], reviewTargets: [], reviewKeys: {}, waiting: 0, classified: 0, held: 0, secondPersonMissing: false, choose: false, standstill: null, unmarked: null, classes: {}, destinations: [], canClassify: false, canDecline: false }]);
  expect(targetFor(personal[0], "review", "second")).toBeNull();
  expect(targetFor(personal[0], "inbox")).toBeNull();
});

test("only admins see publications and only the owner sees private notices", () => {
  const admin = { ...viewer, role: "admin" } as const;
  expect(visibleProjects(viewer, data)[0].pages).toEqual(["requests", "inbox", "visibility"]);
  expect(visibleProjects(admin, data)[0].pages).toEqual(project.pages.slice(0, -1));
  expect(visibleProjects({ ...admin, isOwner: true }, data)[0].pages).toEqual(project.pages);
  expect(visibleProjects(viewer, { ...data, projects: [{ ...project, pages: ["notices"], reviewTargets: [] }] })).toEqual([]);
});

test("a reviewer with no other page opens only an offered correction", () => {
  const review = { ...project, pages: [], reviewTargets: ["second", "third"] };
  expect(targetFor(review)).toEqual({ name: "review", requestId: "second" });
  expect(targetFor(review, "review", "third")).toEqual({ name: "review", requestId: "third" });
  expect(targetFor(review, "review", "old")).toBeNull();
  expect(targetFor(review, "review")).toBeNull();
  expect(targetFor(project, "inbox", "second")).toBeNull();
  expect(targetFor(project, "unknown")).toBeNull();
  expect(targetFor(project)).toEqual({ name: "requests" });
  expect(intakePath("design", { name: "review", requestId: "R#1" })).toBe("/p/design/intake/review/R%231");
  expect(intakePath("design", { name: "requests" })).toBe("/p/design/intake/requests");
});
