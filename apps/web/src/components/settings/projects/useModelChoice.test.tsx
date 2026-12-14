/* CL-665 PR 3: the hook's effort and typed-id rules, in memory. */
import { act, renderHook } from "@testing-library/react";
import { expect, it } from "vitest";
import type { ModelOut } from "../../../api/types";
import { OTHER_MODEL } from "./leadFields";
import { useModelChoice } from "./useModelChoice";

const LIST: ModelOut[] = [
  { kind: "claude", model: "opus", label: "Opus", efforts: ["low", "medium", "high"] },
  { kind: "claude", model: "plain", label: "Plain", efforts: [] },
  { kind: "opencode", model: "free", label: "Free", efforts: [] },
];
const choice = (programs: ("claude" | "opencode")[], extra: { programNoEffort?: string } = {}) =>
  renderHook(() => useModelChoice({ models: LIST, programs, noEffort: "medium", ...extra })).result;

it("a listed model without an effort list gets medium", () => {
  const r = choice(["claude"]);
  act(() => r.current.setModel("plain"));
  expect(r.current.effort).toBe("medium");
});
it("a program that takes no effort gets none, unless the form names one (the assistant forms send medium)", () => {
  expect(choice(["opencode"]).current.effort).toBe("");
  expect(choice(["opencode"], { programNoEffort: "medium" }).current.effort).toBe("medium");
});
it("a typed id stays the model when the list arrives", () => {
  const { result, rerender } = renderHook(({ models }: { models: ModelOut[] | null }) => useModelChoice({ models, programs: ["claude"], noEffort: "medium" }), { initialProps: { models: null as ModelOut[] | null } });
  act(() => result.current.setOtherModel("my-model"));
  rerender({ models: LIST });
  expect(result.current.model).toBe(OTHER_MODEL);
  expect(result.current.modelId).toBe("my-model");
});
it("the Model id field: autocomplete and spell-check off; a space inside the id is wrong, spaces at the ends are not", () => {
  const { result } = renderHook(() => useModelChoice({ models: null, programs: ["claude"], noEffort: "medium" }));
  expect(result.current.idField).toMatchObject({ autoComplete: "off", spellCheck: false });
  act(() => result.current.idField.onChange({ target: { value: "  my-model  " } }));
  expect(result.current.modelBad).toBe(false);
  expect(result.current.otherModel).toBe("  my-model  ");
  expect(result.current.modelId).toBe("my-model");
  act(() => result.current.idField.onChange({ target: { value: "my model" } }));
  expect(result.current.modelBad).toBe(true);
});
it("a start model the list does not hold (a role's) is kept as Another model with its id typed, never replaced by the first listed model (CL-605)", () => {
  const { result } = renderHook(() => useModelChoice({ models: LIST, programs: ["claude"], noEffort: "medium", start: { model: "my-role-model", effort: "high" } }));
  expect(result.current.model).toBe(OTHER_MODEL);
  expect(result.current.modelId).toBe("my-role-model");
  expect(result.current.effort).toBe("high");
});
