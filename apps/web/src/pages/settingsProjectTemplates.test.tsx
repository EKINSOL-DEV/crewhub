/* CL-369 part 2: what a person sees in Settings > Project Templates and Project Types. A member reads (no "New template", no "Add starter templates", the
   assignment selects are locked); an admin gets the buttons, and choosing a template for a kind and saving sends exactly that assignment. */
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

const session = { isAdmin: false };
const setTemplates = vi.fn();
const createType = vi.fn();
const software = { id: "software", label: "Software", explainer: "Builds a product", skills: ["review"], ticketTemplate: "feature", templates: { "*": "feature" }, source: "builtin", usedBy: 2 };
const social = { id: "social", label: "Social Media", explainer: "Posts", skills: ["crewhub-lead"], ticketTemplate: "", templates: { "*": "feature" }, source: "made", version: 3, usedBy: 1 };
const archived = { id: "events", label: "Events", explainer: "Events", skills: [], ticketTemplate: "", templates: {}, source: "made", version: 1, archived: true, usedBy: 0 };
vi.mock("../state/session", () => ({ useSession: () => session }));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../api/projectTypes", () => ({
  useProjectTypes: () => [{ id: "software", label: "Software", explainer: "Builds a product", skills: ["review"], ticketTemplate: "feature", templates: { "*": "feature" } }],
  useAllTypes: () => ({ isPending: false, isError: false, data: [software, social, archived], refetch: vi.fn() }),
  useTypeSkills: () => ({ data: [{ name: "crewhub-lead", summary: "Bookkeeping" }, { name: "review", summary: "Reviews" }] }),
  useCreateType: () => ({ mutateAsync: createType, isPending: false }),
  useUpdateType: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useArchiveType: () => ({ mutate: vi.fn(), isPending: false }),
  useRestoreType: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock("../api/ticketTemplates", () => ({
  isCode: () => false,
  useTemplateList: () => ({
    isPending: false,
    isError: false,
    data: { templates: [
      { name: "feature", label: "Feature", kinds: ["feature"], sections: [{ id: "a", title: "Goal", hint: null }], usedBy: ["software"], version: 1, archived: false },
      { name: "bug-report", label: "Bug report", kinds: ["bug"], sections: [], usedBy: [], version: 1, archived: false },
    ] },
  }),
  useAddStarters: () => ({ mutate: vi.fn(), isPending: false }),
  useSetTypeTemplates: () => ({ mutateAsync: setTemplates, isPending: false }),
}));

import SettingsProjectTemplatesPage from "./SettingsProjectTemplates";
import SettingsProjectTypesPage from "./SettingsProjectTypes";
import SettingsProjectTypePage from "./SettingsProjectType";
import { idFromLabel, typeProblems } from "../components/settings/templates/typeEditor";

afterEach(cleanup);
const at = (ui: React.ReactElement) => render(<MemoryRouter>{ui}</MemoryRouter>);
const editor = (path: string) => render(<MemoryRouter initialEntries={[path]}><Routes><Route path="/settings/projects/section/types/:id" element={<SettingsProjectTypePage />} /></Routes></MemoryRouter>);

it("a member reads templates and types; an admin adds starters and assigns a template to a kind", async () => {
  session.isAdmin = false;
  at(<SettingsProjectTemplatesPage />);
  expect(screen.getByText("Bug report")).toBeInTheDocument();
  expect(screen.queryByTestId("templates-new")).toBeNull();
  expect(screen.queryByTestId("templates-starters")).toBeNull();
  cleanup();
  at(<SettingsProjectTypesPage />);
  expect(within(screen.getByTestId("types-builtin")).getByText("Software")).toBeInTheDocument();
  expect(within(screen.getByTestId("types-yours")).getByText("Social Media")).toBeInTheDocument();
  expect(screen.queryByTestId("types-new")).toBeNull();
  cleanup();
  editor("/settings/projects/section/types/software");
  expect(screen.getByLabelText("Template for Bug")).toBeDisabled();
  expect(screen.queryByTestId("type-save")).toBeNull();
  cleanup();

  session.isAdmin = true;
  at(<SettingsProjectTemplatesPage />);
  expect(screen.getByTestId("templates-new")).toBeInTheDocument();
  expect(screen.getByTestId("templates-starters")).toBeInTheDocument();
  cleanup();
  at(<SettingsProjectTypesPage />);
  expect(screen.getByTestId("types-new")).toBeInTheDocument();
  expect(within(screen.getByTestId("types-yours")).getByText("Events").closest("[data-testid=type-row]")).toHaveTextContent("Not offered for new projects. No project uses it.");
  cleanup();
  editor("/settings/projects/section/types/software");
  await userEvent.selectOptions(screen.getByLabelText("Template for Bug"), "bug-report");
  await userEvent.click(screen.getByTestId("type-save"));
  expect(setTemplates.mock.calls[0][0]).toEqual({ templates: { "*": "feature", bug: "bug-report" } });
});

it("an admin makes a type of their own: what cannot be saved is told, then it is created with the chosen skills and templates", async () => {
  session.isAdmin = true;
  editor("/settings/projects/section/types/new");
  await userEvent.click(screen.getByTestId("type-save"));
  expect(createType).not.toHaveBeenCalled();
  expect(screen.getByTestId("type-problems")).toHaveTextContent("3 things to fix");
  await userEvent.type(screen.getByLabelText("Name"), "Marketing team");
  await userEvent.type(screen.getByLabelText("Explainer"), "For campaigns");
  await userEvent.selectOptions(screen.getByLabelText("Default template"), "feature");
  await userEvent.click(screen.getByLabelText(/crewhub-lead/));
  await userEvent.click(screen.getByTestId("type-save"));
  expect(createType.mock.calls[0][0]).toEqual({ id: "marketing-team", label: "Marketing team", explainer: "For campaigns", skills: ["crewhub-lead"], templates: { "*": "feature" } });
});

it("the id a name becomes, and what keeps a type from being saved", () => {
  expect(idFromLabel("Social Media!")).toBe("social-media");
  expect(idFromLabel("  Événements 2026 ")).toBe("evenements-2026");
  expect(idFromLabel("2026")).toBe("");
  expect(idFromLabel("a".repeat(60))).toHaveLength(32);
  const all = [software, social] as never[];
  expect(typeProblems("", "x", "", all, null)).toEqual(["nameEmpty"]);
  expect(typeProblems("software", "x", "", all, null)).toEqual(["nameBuiltin"]);
  expect(typeProblems("Social media", "x", "", all, null)).toEqual(["nameTaken"]);
  expect(typeProblems("Social media", "x", "", all, "social")).toEqual([]);
  expect(typeProblems("New one", " ", null, all, null)).toEqual(["explainerEmpty", "defaultMissing"]);
});
