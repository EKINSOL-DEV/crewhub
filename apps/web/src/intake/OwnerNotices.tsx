import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { IntakeClient } from "../api/intake";
import type { IntakeOwnerNoticesOut } from "../api/types";
import { Button, Card, Chip } from "../components/primitives";
import { useT } from "../i18n";

type Setting = IntakeOwnerNoticesOut["setting"];
const streams: Setting[] = ["policy", "prompt"];

export function OwnerNotices({ api, personId }: { api: IntakeClient; personId: string }) {
  const { t } = useT();
  const [history, setHistory] = useState<Record<Setting, number[]>>({ policy: [], prompt: [] });
  const policy = history.policy.at(-1);
  const prompt = history.prompt.at(-1);
  const result = useQuery({
    queryKey: ["intake", personId, api.projectId, "notices", policy, prompt],
    queryFn: () => Promise.all([api.notices("policy", policy), api.notices("prompt", prompt)]),
    retry: false,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: true,
  });
  const busy = result.isFetching || result.isPending;
  return <div className="stack intake-view">
    <div className="cluster">
      <h2>{t("intake.notices")}</h2>
      <Button size="sm" disabled={busy} onClick={() => {
        if (policy || prompt) setHistory({ policy: [], prompt: [] });
        else void result.refetch();
      }}>{t("intake.notices.refresh")}</Button>
    </div>
    <p className="muted">{t("intake.notices.hint")}</p>
    {busy ? <p role="status">{t("common.loading")}</p>
      : result.isError ? <p role="alert">{t("intake.loadError")}</p>
      : <div className="intake-pair">
        {streams.map((setting, index) => {
          const { revisions, before } = result.data[index];
          const prior = history[setting];
          const title = t(setting === "policy" ? "intake.policies" : "intake.prompts");
          return <section key={setting} aria-label={title}><Card>
            <Card.Header title={title} />
            <Card.Body className="stack">
              {revisions.length === 0 ? <p className="muted">{t("intake.notices.empty")}</p>
                : <div role="list" aria-label={title} className="stack">
                  {revisions.map((version) => <div key={version} role="listitem" className="cluster">
                    <Chip>{t("intake.version", { version })}</Chip>
                    <span>{t("intake.notices.published")}</span>
                  </div>)}
                </div>}
              {(prior.length > 0 || before !== null) && <div className="cluster intake-section">
                {prior.length > 0 && <Button size="sm" onClick={() =>
                  setHistory({ ...history, [setting]: prior.slice(0, -1) })}>
                  {t("intake.notices.newer")}
                </Button>}
                {before !== null && <Button size="sm" onClick={() =>
                  setHistory({ ...history, [setting]: [...prior, before] })}>
                  {t("intake.notices.older")}
                </Button>}
              </div>}
            </Card.Body>
          </Card></section>;
        })}
      </div>}
  </div>;
}
