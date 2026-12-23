/* CL-960: every page behind the sign-in has the guard against a double tap. Without the line in AppShell nothing else notices. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { AppShell } from "./AppShell";

const guard = vi.hoisted(() => vi.fn());
vi.mock("../state/secondTap", () => ({ useSecondTap: guard }));
vi.mock("../state/session", () => ({ useSession: () => ({ status: "loading", principal: null }) }));
vi.mock("../state/events", () => ({ useLiveStatus: () => ({ limited: false }), useRetryStream: () => () => undefined }));
vi.mock("../state/theme", () => ({ useTheme: () => ({ theme: "light", cycle: () => undefined }) }));
vi.mock("./Toast", () => ({ useToast: () => ({ toast: () => undefined, toastError: () => undefined }) }));

it("the shell puts the guard in place", () => {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><AppShell /></MemoryRouter></QueryClientProvider>);
  expect(screen.getByRole("status")).toBeInTheDocument();
  expect(guard).toHaveBeenCalled();
});
