/* CL-419 slice 3: how far the person is on the guided road, from what the app can tell: the assistant's last run (the desktop routes) and the road's own place kept in this browser
   (`roadStore.ts`). `visible` is the sidebar's "Getting started" list: the desktop owner who chose "Later" and has not given the first task yet. */
import { useDesktopAssistant, needsTrust, type AnswerWord } from "../../api/desktopAssistant";
import { useSession } from "../../state/session";
import { ROAD_STEPS, type RoadStep } from "./GuidedRoad";
import { useRoad } from "./roadStore";

const GOOD: readonly AnswerWord[] = ["ok", "already_running", "restarted"];

export interface RoadProgress { visible: boolean; done: Record<RoadStep, boolean>; current: RoadStep | null }

export function useRoadProgress(): RoadProgress {
  const { isDesktop, isOwner } = useSession();
  const [road] = useRoad();
  const wanted = isDesktop && isOwner && road.later === true && road.taskDone !== true;
  const run = useDesktopAssistant(wanted).data?.run;
  const assistant = !!run && run.state === "finished" && run.answer !== null && GOOD.includes(run.answer) && run.steps.every((s) => GOOD.includes(s.answer)) && !needsTrust(run);
  const done: Record<RoadStep, boolean> = { account: true, assistant, trust: assistant, lead: road.stage === "task" || road.taskDone === true, task: road.taskDone === true };
  const current = ROAD_STEPS.find((s) => !done[s]) ?? null;
  return { visible: wanted && current !== null, done, current };
}
