/* /start (desktop app, owner): the guided road from CL-413's design, OUTSIDE the shell (no sidebar until it is done). The account is made on /setup (step 1); this page carries steps 2 and 3
   (the assistant, its trust) and the "ready" card. It is a VIEW over what the app's own routes say (`GET /api/desktop/assistant`): nothing here is stored, so a reload resumes where the
   run is. A server (no desktop flag) and a person who is not the owner are sent to the app. Steps 4 and 5 (the first project lead, the first task) come next. */
import { useState } from "react";
import { Navigate, useNavigate } from "react-router-dom";
import { startRefusal, useDesktopAssistant, useStartAssistant, type StartRefusal } from "../api/desktopAssistant";
import { AssistantRoad } from "../components/guided/AssistantRoad";
import { GuidedRoad } from "../components/guided/GuidedRoad";
import { FirstTaskCard, MakingCard, ProjectCard } from "../components/guided/LeadRoad";
import { useRoad, writeRoad } from "../components/guided/roadStore";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { PhoneFlow } from "../mobile/flow";
import { useSession } from "../state/session";

export default function StartPage() {
  const { status, isDesktop, isOwner } = useSession();
  const phone = usePageLayout(); // CL-474: the road as one step per screen; the same steps, queries and actions
  if (status === "loading") return <p className="page" role="status" data-testid="page-start">…</p>;
  if (status !== "authed") return <Navigate to="/login" replace />;
  if (!isDesktop || !isOwner) return <Navigate to="/" replace />;
  return <PhoneFlow value={phone}><Road /></PhoneFlow>;
}

function Road() {
  const navigate = useNavigate();
  const { t } = useT();
  const [road] = useRoad();
  const assistant = useDesktopAssistant(true);
  const start = useStartAssistant();
  const [refused, setRefused] = useState<StartRefusal | null>(null);
  const [rechecked, setRechecked] = useState(false);
  const name = assistant.data?.plan?.name ?? "";
  const lead = road.lead?.name ?? "";
  if (road.stage === "project" || road.stage === "making" || road.stage === "task") {
    const detail = { account: t("guided.rail.account.done"), assistant: t("guided.rail.assistant.done", { name }), trust: t("guided.rail.trust.done"), lead: t("guided.rail.assistant.done", { name: lead }) };
    return (
      <GuidedRoad current={road.stage === "task" ? "task" : "lead"} detail={detail}>
        {road.stage === "project" ? <ProjectCard road={road} assistant={assistant.data} onMade={() => undefined} /> : null}
        {road.stage === "making" ? <MakingCard road={road} assistant={assistant.data} onRunning={() => writeRoad({ stage: "task" })} /> : null}
        {road.stage === "task" ? <FirstTaskCard road={road} onDone={(to) => navigate(to)} /> : null}
      </GuidedRoad>
    );
  }
  return (
    <AssistantRoad
      data={assistant.data}
      loadError={assistant.isError}
      pending={start.isPending}
      refused={refused}
      rechecked={rechecked}
      onStart={(body) => {
        setRefused(null);
        setRechecked(false);
        start.mutate(body, { onError: (e) => setRefused(startRefusal(e)), onSuccess: () => setRechecked(true) });
      }}
      onMake={() => writeRoad({ stage: "project" })}
      onLater={() => { writeRoad({ later: true }); navigate("/"); }}
    />
  );
}
