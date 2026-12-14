/* CL-610.10: what a person sees when a page throws while it is drawn (or a route's loader does). Without an `errorElement` the router replaced the WHOLE app with its
   developer screen ("Unexpected Application Error!", a stack trace): no app bar, no menu, no way back, and wider than a phone. This is the kit's `.empty` block: a title,
   one sentence, one primary Button (Reload), and the error's own message folded away in an accordion Card. routes.tsx puts it INSIDE the shell for the shell's pages (the
   bars and the menu stay, so a person can go elsewhere) and on the routes outside the shell. Navigating away clears it (the router does that). */
import { useEffect } from "react";
import { useRouteError } from "react-router-dom";
import { Button, Card } from "../components/primitives";
import { useT } from "../i18n";

function messageOf(error: unknown): string {
  if (error instanceof Error) return error.message;
  return typeof error === "string" ? error : "";
}

export default function RouteError() {
  const { t } = useT();
  const error = useRouteError();
  const message = messageOf(error);
  useEffect(() => console.error("page error", error), [error]);
  return (
    <main className="page" data-testid="page-error">
      <div className="empty" role="alert">
        <h1 className="empty-title">{t("pageError.title")}</h1>
        <p className="empty-text">{t("pageError.text")}</p>
        <Button variant="primary" size="sm" onClick={() => window.location.reload()}>{t("pageError.reload")}</Button>
      </div>
      {message ? (
        <Card variant="accordion" data-testid="page-error-detail">
          <Card.Summary title={t("pageError.detail")} />
          <Card.Body><p className="subtle">{message}</p></Card.Body>
        </Card>
      ) : null}
    </main>
  );
}
