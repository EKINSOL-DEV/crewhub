import { expect, test } from "vitest";
import { translate, type Vars } from "../../i18n";
import { removedText, scheduledTiming } from "@plugins/scheduled-tasks/web/shared";
import { agentToStart } from "@plugins/scheduled-tasks/web/useForm";

const t = (key: string, vars?: Vars) => translate("en", `plugin.scheduled-tasks.${key}`, vars);
const zone = "Europe/Brussels";
const slot = "Tue 22 Dec, 09:00";

test("the saved slot is not a promised launch when the scheduler fails", () => {
  const view = scheduledTiming(t, { zone, schedulerUnavailable: true, paused: false });
  expect(view.notice).toContain("No new runs");
  expect(view.notice).toContain("latest due time");
  expect(view.notice).toContain("history");
  expect(view.zone).toContain(zone);
  expect(view.zone).not.toContain("two minutes");
  expect(view.next(slot)).toContain(slot);
  expect(view.next(slot)).not.toContain("Next run");
  expect(view.next("")).toContain("none");
  expect(view.proposal("Studio")).toContain("Studio");
  expect(view.proposal("Studio")).not.toContain("from the next slot");
  expect(view.empty).not.toContain("when its time comes");
});

test("the emergency brake explains skipped runs without offering catch-up", () => {
  const brake = scheduledTiming(t, { zone, schedulerUnavailable: false, paused: true });
  const both = scheduledTiming(t, { zone, schedulerUnavailable: true, paused: true });
  expect(brake.notice).toContain("Skipped runs");
  expect(both.notice).toContain("unavailable");
  for (const view of [brake, both]) {
    expect(view.notice).toContain("emergency brake");
    expect(view.notice).not.toContain("latest due time");
    expect(view.zone).not.toContain("two minutes");
    expect(view.next(slot)).not.toContain("Next run");
  }
});

test("a refreshed healthy scheduler restores the normal timing and preserves off tasks", () => {
  const pending = scheduledTiming(t, undefined);
  expect(pending.notice).toBeNull();
  expect(pending.zone).not.toContain("two minutes");
  const live = scheduledTiming(t, { zone, schedulerUnavailable: false, paused: false });
  expect(live.notice).toBeNull();
  expect(live.zone).toContain("two minutes");
  expect(live.next(slot)).toContain("Next run");
  expect(live.next("")).toContain("none");
  expect(live.proposal("Studio")).toContain("from the next slot");
});

test("only the tasks without an answer are named, and the others keep their next run", () => {
  const tasks = [{ id: "a", name: "Check the queue" }, { id: "b", name: "Weekly report" }];
  const some = scheduledTiming(t, { zone, schedulerUnavailable: false, paused: false, unanswered: ["a"], tasks });
  expect(some.notice).toContain("Check the queue");
  expect(some.notice).not.toContain("Weekly report");
  expect(some.next(slot, "a")).not.toContain("Next run");
  expect(some.next(slot, "b")).toContain("Next run");
});

test("a task of a removed agent starts with no agent, also when a new one has the name", () => {
  expect(agentToStart({ agent: "web-lead", agentRemoved: { name: "web-lead", again: true } })).toBe("");
  expect(agentToStart({ agent: "web-lead", agentRemoved: null })).toBe("web-lead");
});

test("what is said of a removed agent ends with one full stop, alone and before the next sentence", () => {
  const task = { state: "off", agentRemoved: { name: "web-lead", again: true } } as Parameters<typeof removedText>[1];
  expect(removedText(t, task)).toBe("web-lead was removed. Choose who takes this over and switch the task on.");
  expect(removedText(t, task, true)).toBe("web-lead was removed. Choose who takes this over and switch the task on. There is a new agent with that name: it is another one.");
});
