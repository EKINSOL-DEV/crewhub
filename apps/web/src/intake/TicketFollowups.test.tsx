import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test, vi } from "vitest";
import { TicketFollowups } from "./TicketFollowups";

const { send, directory } = vi.hoisted(() => ({ send: vi.fn(), directory: vi.fn() }));
vi.mock("./Directory", () => ({ useDirectory: directory }));

test("a cached conversation belongs only to its inbox reader, project and ticket", () => {
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
  client.setQueryData(["intake-ticket", "reader", "P", "T"], [{ revision: 1, author: "Mira", body: "<plain>", files: [] }]);
  const view = (personId: string, page: string, ticketId: string) => {
    directory.mockReturnValue({ personId, send, projects: [{ slug: "design", projectId: "P", pages: [page] }] });
    return renderToStaticMarkup(
      <QueryClientProvider client={client}><TicketFollowups slug="design" ticketId={ticketId} /></QueryClientProvider>,
    );
  };
  expect(view("reader", "requests", "T")).toBe("");
  expect(view("other", "inbox", "T")).toBe("");
  expect(view("reader", "inbox", "other")).toBe("");
  expect(view("reader", "inbox", "T")).toContain("&lt;plain&gt;");
  expect(send).not.toHaveBeenCalled();
});
