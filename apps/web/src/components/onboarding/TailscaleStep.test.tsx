/* CL-729: the Tailscale step on a server that is not the desktop app. The server that serves the sharing page (a crewhub SERVICE install) gets the paste flow in the service's own words; a server that answers
   404 (the container install), a refusal or a network error gets the checklist; only the owner asks at all. */
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const sharing = vi.fn();
const session = { isDesktop: false, isOwner: true };
vi.mock("../../state/session", () => ({ useSession: () => session }));
vi.mock("../../api/desktop", () => ({ useDesktopSharing: (enabled: boolean) => sharing(enabled), useSetDesktopSharing: () => ({ mutate: vi.fn(), isPending: false }) }));
vi.mock("../../api/tools", () => ({ useTools: () => ({ data: undefined, isError: false }) }));

import { TailscaleStep } from "./TailscaleStep";

afterEach(() => { cleanup(); vi.clearAllMocks(); session.isOwner = true; });
const show = () => render(<TailscaleStep step={{} as never} />);

it("where the server serves the sharing page the owner gets the paste flow with the service's words", () => {
  sharing.mockReturnValue({ data: { host: null, active: false, port: 8421, listening: false }, isLoading: false, isError: false });
  show();
  const body = screen.getByTestId("step-body-tailscale");
  expect(body).toHaveAttribute("data-variant", "service");
  expect(body).toHaveTextContent("always the service's port plus one");
  expect(body).toHaveTextContent("crewhub service restart");
  expect(body).not.toHaveTextContent("this Mac");
  expect(body).not.toHaveTextContent(/the app|the window/);
  expect(screen.getByLabelText("Your Tailscale address")).toBeInTheDocument();
});

it("a 404 or any error falls back to the checklist, never to an empty step", () => {
  sharing.mockReturnValue({ data: undefined, isLoading: false, isError: true });
  show();
  const body = screen.getByTestId("step-body-tailscale");
  expect(body).not.toHaveAttribute("data-variant");
  expect(body).toHaveTextContent("Tell crewhub its Tailscale name");
});

it("someone who is not the owner never sends the request and sees the checklist", () => {
  session.isOwner = false;
  sharing.mockReturnValue({ data: undefined, isLoading: false, isError: false });
  show();
  expect(sharing).toHaveBeenCalledWith(false);
  expect(screen.getByTestId("step-body-tailscale")).toHaveTextContent("Tell crewhub its Tailscale name");
});
