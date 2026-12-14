/* CL-248 Q2: the desktop app offers to install Claude Code, on the wizard's first step, and only when the machine reports no agent software at
   all. It asks first and does nothing until the owner clicks "Yes": no button is focused, nothing is preselected. "No" is for this view only and
   changes nothing on the server. Every outcome is its own sentence (a fixed word from the server, never the program's text). */
import { useState } from "react";
import { useClaudeInstall, useRetryClaudeInstall, useStartClaudeInstall } from "../../api/desktop";
import { useT } from "../../i18n";
import { ComputerOnly } from "../../mobile/flow";
import { Button, Card } from "../primitives";

/** The words after which another try can pass; the others say what to do instead. */
const RETRY = new Set(["no_network", "bad_checksum", "install_failed", "timeout", "unknown", "bad_release", "cleanup_failed"]); // start again; never for the hold, which goes through Try again (retry)
/** A finished run is shown for an hour (the vendor time-out word is shown until the owner chooses Try again); after that the page is quiet (the Environment rows say what is installed). */
const SHOWN_FOR_S = 3600;

export function ClaudeInstallCard({ agentSoftwareReported, onChecked }: { agentSoftwareReported: boolean; onChecked: () => void }) {
  const { t } = useT();
  const state = useClaudeInstall(true);
  const start = useStartClaudeInstall();
  const retry = useRetryClaudeInstall();
  const [declined, setDeclined] = useState(false);
  const data = state.data;
  if (!data) return null;
  const { run, offer } = data;
  const recent = run.startedAt !== null && Date.now() / 1000 - run.startedAt < SHOWN_FOR_S;
  const go = () => { if (offer) start.mutate(offer.digest); };
  const busy = run.state === "running" || start.isPending;
  if (busy) {
    return <Card variant="notice" role="status" data-testid="claude-install" data-state="running"><Card.Body><p className="notice-text"><span className="notice-title">{t("onboarding.claude.running")}</span></p></Card.Body></Card>;
  }
  // a hold (the vendor's installer may still be running: a time-out, an unreadable or unfinished run) shows until the owner chooses Try again,
  // which is the ONLY way out: `start` is refused while it stands, so this card never offers start for it
  const held = (run.state === "finished" && run.answer === "timeout_vendor_may_run") || run.state === "unknown";
  if (held) {
    return (
      <Card variant="notice" state="attention" role="status" data-testid="claude-install" data-state="finished" data-answer="timeout_vendor_may_run">
        <Card.Body>
          <p className="notice-text"><span className="notice-hint">{t("onboarding.claude.answer.timeout_vendor_may_run")}</span></p>
          <ComputerOnly><div className="notice-actions"><Button size="sm" disabled={retry.isPending} onClick={() => retry.mutate()}>{t("onboarding.claude.tryAgain")}</Button></div></ComputerOnly>
        </Card.Body>
      </Card>
    );
  }
  if (run.state === "finished" && run.answer && recent) {
    const word = run.answer;
    return (
      <Card variant="notice" state={word === "ok" || word === "already_present" ? undefined : "attention"} role="status" data-testid="claude-install" data-state="finished" data-answer={word}>
        <Card.Body>
          <p className="notice-text"><span className="notice-hint">{t(`onboarding.claude.answer.${word}`)}</span></p>
          <div className="notice-actions">
            {word === "ok" || word === "already_present" ? <Button size="sm" onClick={onChecked}>{t("onboarding.env.again")}</Button> : null}
            {RETRY.has(word) && offer ? <ComputerOnly><Button size="sm" onClick={go}>{t("onboarding.claude.tryAgain")}</Button></ComputerOnly> : null}
          </div>
        </Card.Body>
      </Card>
    );
  }
  if (declined) {
    return <Card variant="notice" role="status" data-testid="claude-install" data-state="declined"><Card.Body><p className="notice-text"><span className="notice-hint">{t("onboarding.claude.declined")}</span></p></Card.Body></Card>;
  }
  if (!offer || agentSoftwareReported) return null;
  /* The offer is a question with two buttons (Yes starts an install on the computer): a phone does not ask it, the tool rows say what is installed. */
  return (
    <ComputerOnly>
    <Card variant="notice" state="attention" role="group" aria-labelledby="claude-install-title" data-testid="claude-install" data-state="ask">
      <Card.Body>
        <p className="notice-text">
          <span className="notice-title" id="claude-install-title">{t("onboarding.claude.title")}</span>
          <span className="notice-hint">{t("onboarding.claude.text")}</span>
        </p>
        <details className="tools-advanced">
          <summary>{t("onboarding.claude.how")}</summary>
          <ol>{[1, 2, 3, 4, 5, 6].map((n) => <li key={n}>{t(`onboarding.claude.how.${n}`)}</li>)}</ol>
        </details>
        <div className="notice-actions">
          <Button size="sm" onClick={go}>{t("onboarding.claude.yes")}</Button>
          <Button size="sm" onClick={() => setDeclined(true)}>{t("onboarding.claude.no")}</Button>
        </div>
      </Card.Body>
    </Card>
    </ComputerOnly>
  );
}
