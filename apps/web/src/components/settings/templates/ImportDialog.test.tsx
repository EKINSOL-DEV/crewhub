/* CL-377 S4: the Import dialog: a file is checked first, every clash needs a choice (nothing preselected) before Import is possible, a built-in type offers only "copy",
   and what the server left out is shown. */
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { ImportPlanOut } from "../../../api/types";

const plan: ImportPlanOut = {
  planDigest: "a".repeat(64),
  items: [
    { kind: "template", key: "mine", label: "Mine", status: "new", choices: [], leftOut: [] },
    { kind: "template", key: "same", label: "Same one", status: "same", choices: [], leftOut: [] },
    { kind: "template", key: "clash", label: "Clashing", status: "clash", choices: ["keep", "replace", "copy"], leftOut: [] },
    { kind: "type", key: "marketing", label: "Marketing", status: "clash", choices: ["copy"], reason: "builtin", leftOut: ["skill:no-such-skill"] },
    { kind: "template", key: "big", label: "Big", status: "invalid", choices: [], problem: "A template has 1 to 12 sections", leftOut: [] },
  ],
};
const previewMutate = vi.fn((_file: unknown, o: { onSuccess: (p: ImportPlanOut) => void }) => o.onSuccess(plan));
const applyMutate = vi.fn((_b: unknown, o: { onSuccess: (r: unknown) => void }) => o.onSuccess({ added: ["template:mine"], copied: ["type:marketing-2"], kept: ["template:clash"], leftOut: ["marketing:skill:no-such-skill"] }));
vi.mock("../../../api/projectTypes", () => ({
  useImportPreview: () => ({ mutate: previewMutate, isPending: false }),
  useImportApply: () => ({ mutate: applyMutate, isPending: false }),
}));
vi.mock("../../../i18n", async () => {
  const dict = (await import("../../../i18n/en/projects")).default as Record<string, string>;
  return { useT: () => ({ t: (k: string, v?: Record<string, string | number>) => (dict[k] ?? k).replace(/\{(\w+)\}/g, (_m, n: string) => String(v?.[n] ?? "")) }) };
});

import { allChosen, ImportDialog } from "./ImportDialog";

afterEach(() => { cleanup(); vi.clearAllMocks(); });

it("checks the file, needs a choice for every clash, and says what was left out and what happened", async () => {
  const close = vi.fn();
  render(<ImportDialog onClose={close} />);
  const file = new File([JSON.stringify({ format: "crewhub-project-types", version: 1 })], "types.json", { type: "application/json" });
  Object.defineProperty(file, "text", { value: () => Promise.resolve(JSON.stringify({ format: "crewhub-project-types", version: 1 })) });
  expect(screen.getByTestId("import-check")).toBeDisabled(); // no file yet
  await userEvent.upload(screen.getByTestId("import-file"), file);
  await userEvent.click(screen.getByTestId("import-check"));
  expect(previewMutate).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("import-new")).toHaveTextContent("Mine");
  expect(screen.getByTestId("import-same")).toHaveTextContent("Same one");
  expect(screen.getByTestId("import-left")).toHaveTextContent("Skill no-such-skill: not on this crewhub");
  expect(screen.getByTestId("import-left")).toHaveTextContent("A template has 1 to 12 sections"); // the server's sentence
  const [templateClash, typeClash] = screen.getAllByTestId("import-clash").map((c) => within(c).getByRole("combobox") as HTMLSelectElement);
  expect(templateClash!.value).toBe(""); // nothing preselected
  expect([...typeClash!.options].map((o) => o.textContent)).toEqual(["Choose…", "Import as copy"]); // a built-in id: copy only
  expect(screen.getByTestId("import-go")).toBeDisabled();
  await userEvent.selectOptions(templateClash!, "keep");
  expect(screen.getByTestId("import-go")).toBeDisabled(); // one clash is still open
  await userEvent.selectOptions(typeClash!, "copy");
  expect(screen.getByTestId("import-go")).toBeEnabled();
  await userEvent.click(screen.getByTestId("import-go"));
  expect(applyMutate.mock.calls[0]![0]).toMatchObject({ choices: { "template:clash": "keep", "type:marketing": "copy" }, planDigest: plan.planDigest, fileName: "types.json" });
  expect(screen.getByTestId("import-done")).toHaveTextContent("Added: mine");
  expect(screen.getByTestId("import-done")).toHaveTextContent("Copied: marketing-2");
});

it("'Keep mine for every clash' only sets what may be kept; a file that is not JSON says so", async () => {
  expect(allChosen(plan, {})).toBe(false);
  expect(allChosen(plan, { "template:clash": "keep", "type:marketing": "copy" })).toBe(true);
  render(<ImportDialog onClose={vi.fn()} />);
  const bad = new File(["{not json"], "bad.json", { type: "application/json" });
  Object.defineProperty(bad, "text", { value: () => Promise.resolve("{not json") });
  await userEvent.upload(screen.getByTestId("import-file"), bad);
  expect(await screen.findByTestId("import-error")).toHaveTextContent("That file is not JSON.");
  expect(screen.getByTestId("import-check")).toBeDisabled();
});
