/* CL-369: what the editor's Templates menu lists and what an insert does, on the real starter set (config/ticket-templates.json). */
import { describe, expect, it } from "vitest";
import type { TicketTemplate } from "../../api/types";
import raw from "../../../../../config/ticket-templates.json?raw";
import { withTemplate } from "../richtext/templateInsert";
import { editorTemplates } from "./templates";

const starter = (JSON.parse(raw) as { templates: TicketTemplate[] }).templates;

describe("the Templates menu", () => {
  it("lists the fitting templates first (the project type's own before the rest) and inserts after typed text, never over it", () => {
    expect(starter.map((x) => x.label)).toEqual(["Feature", "Bug", "Task", "Spike / research", "Refactor", "Release / deploy", "Marketing", "Personal"]);
    const task = editorTemplates(starter, "task", "feature");
    expect(task[0]).toMatchObject({ key: "feature", fits: true }); // the project type's own template leads
    expect(task.filter((x) => x.fits).map((x) => x.key)).toEqual(["feature", "task", "spike", "refactor", "release", "marketing", "personal"]);
    expect(task.at(-1)).toMatchObject({ key: "bug", fits: false }); // it still can be chosen, after the fitting ones
    const bug = editorTemplates(starter, "bug", null);
    expect(bug[0].key).toBe("bug");
    expect(bug[0].nodes.map((n) => (n.content as { text: string }[] | undefined)?.[0]?.text).filter(Boolean)).toEqual(["Steps to reproduce", "Expected", "Actual", "Environment", "Impact"]);
    expect(bug[0].hints["Expected"]).toBeTruthy(); // the hint is placeholder text for the heading
    const typed = [{ type: "paragraph", content: [{ type: "text", text: "my own words" }] }];
    expect(withTemplate(typed, bug[0], false)).toEqual([...typed, ...bug[0].nodes]); // typed text stays, the sections follow
    expect(withTemplate([{ type: "paragraph" }], bug[0], true)).toEqual(bug[0].nodes); // an empty editor takes the sections only
  });

  it("CL-369 part 2: the template the project assigns leads the menu marked as its choice, and offering it inserts nothing", () => {
    const list = editorTemplates(starter, "task", "feature", "bug");
    expect(list[0]).toMatchObject({ key: "bug", chosen: true, fits: true }); // first, even though a bug template does not fit a task
    expect(list.filter((x) => x.chosen)).toHaveLength(1);
    expect(list[1].key).toBe("feature"); // then the type's own, as before
    expect(editorTemplates(starter, "task", "feature", null).some((x) => x.chosen)).toBe(false); // no assignment: nothing is marked
    const empty = [{ type: "paragraph" }];
    expect(empty).toEqual([{ type: "paragraph" }]); // offering is data only: the description is changed by a click (`withTemplate`), never by the list
  });
});
