/* CL-968: a model name that the program's list does not hold says so before it is saved, in the one group of fields that every form uses. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ApiError, api } from "../../../api/client";
import { useModels } from "../../../api/models";
import type { ModelOut } from "../../../api/types";
import { ModelChangeForm } from "../../agents/ModelChangeForm";
import { modelRemark } from "./leadFields";
import table from "./modelRemark.cases.json";
import { useModelChoice } from "./useModelChoice";

const LIST: ModelOut[] = [
  { kind: "codex", model: "gpt-6-sol", label: "GPT-6-Sol", efforts: ["low", "medium"] },
  { kind: "codex", model: "gpt-6-luna", label: "GPT-6-Luna", efforts: ["low", "medium"] },
  { kind: "claude", model: "opus", label: "Opus", efforts: ["low", "medium"] },
];
const saved = vi.fn();

function Form({ current }: { current: string }) {
  const choice = useModelChoice({ models: useModels(), programs: ["codex"], noEffort: "medium", start: { model: current } });
  return <ModelChangeForm choice={choice} ids={{ model: "m", effort: "e", other: "o" }} current={current} question={(m) => `Set ${m}?`} pending={false} onConfirm={() => saved(choice.modelId)} onCancel={() => undefined} />;
}
async function form(answer: () => Promise<unknown>, current = "gpt-6-sol") {
  saved.mockReset();
  vi.spyOn(api, "get").mockImplementation(answer as typeof api.get);
  await act(async () => { render(<QueryClientProvider client={new QueryClient()}><Form current={current} /></QueryClientProvider>); });
}
const list = (models: ModelOut[]) => () => Promise.resolve({ models });
const type = (id: string) => {
  fireEvent.change(screen.getByLabelText("Model"), { target: { value: "_other" } });
  fireEvent.change(screen.getByLabelText("Model id"), { target: { value: id } });
};
const remark = () => screen.queryByTestId("model-remark");

it("a listed model says nothing; a name with other capitals is offered in its right form, and one press takes it", async () => {
  await form(list(LIST));
  expect(remark()).toBeNull();
  type("GPT-6-Luna");
  expect(remark()?.textContent).toBe("Codex knows this model as gpt-6-luna. With other capitals an agent may not start.");
  fireEvent.click(screen.getByRole("button", { name: "Use gpt-6-luna" }));
  expect(remark()).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Yes, set it" }));
  expect(saved).toHaveBeenCalledWith("gpt-6-luna");
});

it("a name outside the list gives the warning before it is saved, and can be saved", async () => {
  await form(list(LIST));
  type("opus"); // the list of another program does not count
  expect(remark()?.textContent).toBe("This model is not in the list of Codex. An agent with this model may not start.");
  expect(saved).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Yes, set it" }));
  expect(saved).toHaveBeenCalledWith("opus");
});

it("a stored model that the list does not hold says so as soon as the form opens", async () => {
  await form(list(LIST), "GPT-7");
  await waitFor(() => expect(remark()?.dataset.why).toBe("unlisted"));
});

it.each([["cannot be read", () => Promise.reject(new ApiError(500, "network", "no"))], ["is empty", list([])]])("a list that %s: the page says so and refuses nothing", async (_what, answer) => {
  await form(answer);
  await waitFor(() => expect(remark()?.textContent).toBe("crewhub cannot read the list of models of Codex, so it cannot check this name."));
  fireEvent.click(screen.getByRole("button", { name: "Yes, set it" }));
  expect(saved).toHaveBeenCalledWith("gpt-6-sol");
});

it("while the list is being read nothing is said", async () => {
  await form(() => new Promise(() => undefined));
  expect(remark()).toBeNull();
});

it.each(table.cases)("$kind $model: $why", (c) => {
  const said = modelRemark(table.catalog as ModelOut[], false, c.kind, c.model);
  expect(said).toEqual(c.why === null ? null : c.known === undefined ? { why: c.why } : { why: c.why, known: c.known });
});
