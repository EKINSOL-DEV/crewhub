/* The terminal view of ONE agent (CL-532 slice F), inside its chat: what the pane shows now (monospace, read only), and after ONE "Enable input" tap the closed key pad, one line of text and, only when the host
   says the folder-trust question is on the screen, ONE button that answers it. The page never builds the trust sequence from keys. Every server refusal is shown in its own words. State lives in memory only
   (useTerminalView). Primitives only: Button, Field, Chip; tokens only; every string through i18n. */
import { useEffect, useState } from "react";
import { useT } from "../../i18n";
import { Button, Chip, Field } from "../primitives";
import { useTerminalView, type KeyWord } from "./useTerminalView";
import "./terminal.css";

const KEYS: KeyWord[] = ["Up", "Down", "Enter", "Escape", "Tab", "y", "n"];
const TEXT_MAX = 200;
const count = (text: string) => [...text].length; // characters as the server counts them (code points), not UTF-16 units

/* Spelled out: a key built from a value is not checked against the table. */
const REASON: Record<string, string> = {
  closed: "terminal.closed.closed",
  left: "terminal.closed.left",
  expired: "terminal.closed.expired",
  idle: "terminal.closed.idle",
  binding_changed: "terminal.closed.binding_changed",
  not_agent: "terminal.closed.not_agent",
  signed_out: "terminal.closed.signed_out",
  host_gone: "terminal.closed.host_gone",
  owner_changed: "terminal.closed.owner_changed",
  taken_over: "terminal.closed.taken_over",
  open_elsewhere: "terminal.closed.open_elsewhere",
};
const KEY_LABEL: Record<KeyWord, string> = { Up: "terminal.key.Up", Down: "terminal.key.Down", Enter: "terminal.key.Enter", Escape: "terminal.key.Escape", Tab: "terminal.key.Tab", y: "terminal.key.y", n: "terminal.key.n" };

export function TerminalView({ agentId, name, onBack }: { agentId: string; name: string; onBack: () => void }) {
  const { t } = useT();
  const view = useTerminalView(agentId, true);
  const { state } = view;
  const [line, setLine] = useState("");
  /* The typed line is dropped the moment the view is not open any more (closed, idle, signed out, a binding change). */
  useEffect(() => {
    if (state.phase !== "open") setLine("");
  }, [state.phase]);
  const used = count(line);
  const canSend = state.input && !state.busy && used >= 1 && used <= TEXT_MAX;
  /* The field is cleared ON SUBMIT, before the answer: the line is in no state while the request runs, and a refused send shows the server's sentence and never puts the text back. */
  const sendLine = () => {
    if (!canSend) return;
    const sent = line;
    setLine("");
    void view.text(sent);
  };
  const header = (
    <div className="terminal-bar">
      <Button size="sm" onClick={() => { view.close(); onBack(); }}>{t("terminal.back")}</Button>
      {state.phase === "open" ? <Chip data-testid="terminal-mode" data-input={state.input ? "on" : "off"}>{t(state.input ? "terminal.inputOn" : "terminal.readonly")}</Chip> : null}
    </div>
  );
  if (state.phase === "opening")
    return (
      <div className="terminal-view" data-testid="terminal-view">
        {header}
        <p role="status" className="terminal-note">{t("terminal.opening")}</p>
      </div>
    );
  if (state.phase === "elsewhere")
    return (
      <div className="terminal-view" data-testid="terminal-view" data-phase="elsewhere">
        {header}
        <p role="alert" className="terminal-note">{state.message}</p>
        <div className="terminal-actions"><Button variant="primary" onClick={view.takeOver}>{t("terminal.elsewhere.open")}</Button></div>
      </div>
    );
  if (state.phase === "failed")
    return (
      <div className="terminal-view" data-testid="terminal-view" data-phase="failed">
        {header}
        <p role="alert" className="terminal-note">{state.message || t("terminal.failed")}</p>
        <div className="terminal-actions"><Button onClick={view.takeOver}>{t("terminal.retry")}</Button></div>
      </div>
    );
  if (state.phase === "closed")
    return (
      <div className="terminal-view" data-testid="terminal-view" data-phase="closed">
        {header}
        <p role="status" className="terminal-note">{t(REASON[state.reason ?? "closed"] ?? "terminal.closed.closed")}</p>
        <div className="terminal-actions"><Button onClick={view.takeOver}>{t("terminal.openAgain")}</Button></div>
      </div>
    );
  const text = state.lines.join("\n");
  return (
    <div className="terminal-view" data-testid="terminal-view" data-phase="open" onPointerDown={view.touch} onKeyDown={view.touch}>
      {header}
      <pre className="terminal-screen" tabIndex={0} aria-label={t("terminal.screen", { name })} data-testid="terminal-screen">{text.trim() === "" ? t("terminal.screen.empty") : text}</pre>
      <p className="terminal-note hint">{t("terminal.refresh")}</p>
      {state.input && state.hint === "trust" ? (
        /* The folder-trust question is on the screen: a plain key or line is refused then, so only the one closed answer is offered; the keys and the line come back when the hint is gone. */
        <div className="terminal-controls" data-testid="terminal-controls" data-hint="trust">
          <div className="terminal-trust">
            <Button variant="primary" disabled={state.busy} onClick={() => void view.trust()}>{t("terminal.trust")}</Button>
            <span className="hint">{t("terminal.trustHint")}</span>
          </div>
        </div>
      ) : state.input ? (
        <div className="terminal-controls" data-testid="terminal-controls">
          <div className="terminal-keys" role="group" aria-label={t("terminal.keys")}>
            {KEYS.map((k) => (
              <Button key={k} className="terminal-key" disabled={state.busy} aria-label={t("terminal.keyOf", { key: t(KEY_LABEL[k]) })} onClick={() => void view.key(k)}>{t(KEY_LABEL[k])}</Button>
            ))}
          </div>
          {/* Not a <form> and no name: the browser has nothing to restore or offer; the line is cleared on send and on close. */}
          <div className="terminal-line" onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); sendLine(); } }}>
            <Field label={t("terminal.text")} hint={t("terminal.text.hint", { n: used })} value={line} autoComplete="off" autoCorrect="off" autoCapitalize="off" spellCheck={false} data-1p-ignore data-lpignore="true" onChange={(e) => setLine(e.target.value)} />
            <Button variant="primary" disabled={!canSend} onClick={sendLine}>{t("terminal.send")}</Button>
          </div>
        </div>
      ) : (
        <div className="terminal-enable">
          {state.hint === "trust" ? <p className="terminal-note" role="status">{t("terminal.trustAsk")}</p> : null}
          <Button variant="primary" disabled={state.busy} onClick={() => void view.enableInput()}>{t("terminal.enable")}</Button>
          <p className="hint">{t("terminal.enableHint", { name })}</p>
        </div>
      )}
      {state.refusal ? <p role="alert" className="terminal-refusal" data-testid="terminal-refusal">{state.refusal}</p> : null}
    </div>
  );
}
