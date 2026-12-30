import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { RolesOff } from "./RolesOff";

const get = vi.fn<(path: string) => Promise<unknown>>();
const post = vi.fn<(path: string) => Promise<unknown>>();
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (path: string) => get(path), post: (path: string) => post(path) } }));
const toast = vi.fn();
vi.mock("../Toast", () => ({ useToast: () => ({ toast }) }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

/** The server: where the switch stands, or that the question fails; and the setting of the boundary, or that it cannot be read. */
function open(position: unknown, boundary: unknown = "log") {
  const now = { position };
  get.mockImplementation(async (path) => {
    const said = path === "/api/access/state" ? now.position : boundary;
    if (said instanceof Error) throw said;
    return path === "/api/access/state" ? { position: said } : { feature: { key: "agent_write_boundary", value: said, revision: 1 } };
  });
  render(<QueryClientProvider client={new QueryClient()}><RolesOff /></QueryClientProvider>);
  return now;
}
const broken = () => new ApiError(403, "forbidden", "x");
const button = (name: string) => screen.getByRole("button", { name, hidden: true });

it("shows nothing while the roles are off", async () => {
  open("off");
  await waitFor(() => expect(get).toHaveBeenCalledWith("/api/access/state"));
  await new Promise((done) => setTimeout(done));
  expect(screen.queryByTestId("roles-off")).toBeNull();
});

it.each([
  ["on", "on", "The project roles are on."],
  ["unreadable", null, "crewhub cannot read whether the project roles are on."],
  ["a question that fails", broken(), "This page could not ask crewhub"],
])("offers Off when the switch is %s, also while the boundary cannot be read", async (_, position, says) => {
  open(position, broken());
  expect(await screen.findByTestId("roles-off")).toHaveTextContent(says);
  fireEvent.click(button("Turn the roles off"));
  expect(screen.getByText("The write boundary for agents then counts as its own setting stands.")).toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
});

it.each(["off", "log", "on", broken()])("on Log it says that nothing was refused yet, whatever the boundary is", async (mode) => {
  open("log", mode);
  expect(await screen.findByTestId("roles-off")).toHaveTextContent("They refuse nothing.");
  fireEvent.click(button("Turn the roles off"));
  expect(screen.getByText(/On Log the project roles refused nothing yet\./)).toBeInTheDocument();
  expect(screen.queryByText(/no longer refuses/)).toBeNull();
  expect(screen.queryByText(/Where Intake is on/)).toBeNull(); // on Log it was closed already
  expect(screen.queryByText(/Where the owner allowed a plugin/)).toBeNull(); // and these stopped already
});

it.each([["off", "no longer refuses an agent anything"], ["log", "refuses nothing"], ["on", "keeps refusing"]])("says before the click what the boundary does then, when it is %s", async (mode, says) => {
  open("on", mode);
  await screen.findByTestId("roles-off");
  fireEvent.click(button("Turn the roles off"));
  expect(await screen.findByText(new RegExp(`and that is .*${says}`))).toBeInTheDocument();
  expect(screen.getByText(/^Where Intake is on, its pages close/)).toBeInTheDocument();
  expect(screen.getByText("Where the owner allowed a plugin to refuse changes, that stops too, until the project roles are on again.")).toBeInTheDocument();
});

it.each<[string, unknown, number]>([["On", "on", 1], ["Log", "log", 0], ["unreadable", null, 0], ["not known", broken(), 0]])("says how they go on again only when they are on: %s", async (_, position, n) => {
  open(position);
  await screen.findByTestId("roles-off");
  fireEvent.click(button("Turn the roles off"));
  expect(screen.queryAllByText(/^Turning them on again takes a few steps: put them on Log, turn the agent write boundary on,/)).toHaveLength(n);
});

it("turns them off after the second click, says so and goes away", async () => {
  const now = open("on");
  post.mockImplementation(async () => { now.position = "off"; return { position: "off" }; });
  await screen.findByTestId("roles-off");
  fireEvent.click(button("Turn the roles off"));
  fireEvent.click(button("Turn off"));
  await waitFor(() => expect(screen.queryByTestId("roles-off")).toBeNull());
  expect(post.mock.calls).toEqual([["/api/project-access/enforcing/off"]]);
  expect(toast).toHaveBeenCalledWith("The project roles are off.");
});

it.each([
  [new ApiError(503, "unavailable", "The settings of crewhub cannot be written, so the project roles were not turned off."), "cannot be written"],
  [new ApiError(403, "owner_only", "Only the owner may do this."), "Only the owner may do this."],
  [new ApiError(403, "forbidden", "You cannot do this."), "You cannot do this."],
  [new ApiError(500, "network", "x"), "It is not certain that the project roles are off."],
  [new ApiError(0, "network", "x"), "It is not certain that the project roles are off."],
  [new Error("the line broke"), "It is not certain that the project roles are off."],
])("keeps the button and says what went wrong: %s", async (error, says) => {
  open("on");
  post.mockRejectedValue(error);
  await screen.findByTestId("roles-off");
  fireEvent.click(button("Turn the roles off"));
  fireEvent.click(button("Turn off"));
  expect(await screen.findByRole("alert")).toHaveTextContent(says);
  expect(button("Turn the roles off")).toBeEnabled();
  expect(toast).not.toHaveBeenCalled();
});
