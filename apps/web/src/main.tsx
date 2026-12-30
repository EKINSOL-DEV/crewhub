import "@fontsource-variable/archivo";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import { request } from "./api/client";
import { routes } from "./routes";
import { AppProviders } from "./state/AppProviders";

const router = createBrowserRouter(routes);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AppProviders intake={request}>
      <RouterProvider router={router} />
    </AppProviders>
  </StrictMode>,
);
