/* A project page that keeps its desktop content on a phone and only gets the phone's app bar (CL-474 slice 9): Overview and a Milestone. It renders nothing; the bar
   (project and section dropdown, New ticket) lives while the page does. */
import { useProjectBar, type Section } from "./projectBar";

export function ProjectBarOnly({ slug, current }: { slug: string; current: Section }) {
  useProjectBar({ slug, current, archived: null, search: "" });
  return null;
}
