/* CL-377 S3: the Export dialog lists what the file holds (and what never is) and saves exactly the content it read, under a name made from the id. */
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

const file = {
  format: "crewhub-project-types", version: 1, exportedAt: "2026-10-15T12:00:00.000Z",
  types: [{ id: "studio", label: "Studio", explainer: "x", skills: ["crewhub-lead"], templates: { "*": "marketing" } }],
  templates: [{ name: "marketing", label: "Marketing", kinds: ["task"], body: { v: 1, profile: "ticket", doc: { type: "doc", content: [] } }, hints: {} }],
};
const state = { data: file as typeof file | undefined };
vi.mock("../../../api/projectTypes", () => ({ useExportFile: () => ({ data: state.data, isPending: state.data === undefined, isError: false }) }));
vi.mock("../../Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock("../../../i18n", async () => {
  const dict = (await import("../../../i18n/en/projects")).default as Record<string, string>;
  return { useT: () => ({ t: (k: string, v?: Record<string, string | number>) => (dict[k] ?? k).replace(/\{(\w+)\}/g, (_m, n: string) => String(v?.[n] ?? "")) }) };
});

import { ExportDialog, exportFileName } from "./ExportDialog";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const type = { id: "studio", label: "Studio", explainer: "x", skills: ["crewhub-lead"], ticketTemplate: "marketing" };

it("lists what is in the file and what never is, and downloads exactly that content", async () => {
  const saved: Blob[] = [];
  Object.assign(URL, { createObjectURL: (b: Blob) => (saved.push(b), "blob:x"), revokeObjectURL: () => undefined });
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
  const close = vi.fn();
  render(<ExportDialog type={type} onClose={close} />);
  const contents = screen.getByTestId("export-contents");
  expect(contents).toHaveTextContent("Templates (1): Marketing");
  expect(contents).toHaveTextContent("Skills, by name only: crewhub-lead");
  expect(screen.getByTestId("export-never")).toHaveTextContent("tickets, projects, members, agents, access keys or secrets");
  await userEvent.click(screen.getByTestId("export-download"));
  expect(click).toHaveBeenCalledTimes(1);
  expect(JSON.parse(await saved[0]!.text())).toEqual(file); // the file saved is the file that was listed
  expect(close).toHaveBeenCalled();
  expect(exportFileName("studio")).toBe("crewhub-type-studio.json");
});
