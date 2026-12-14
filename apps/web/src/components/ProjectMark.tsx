/* A project's mark (kit `.project-mark`): the owner's uploaded picture when it has one (CL-583), else the project's icon, else its two-letter
   key, tinted with its palette colour (`data-tone`); a project with none of them keeps the neutral initials mark. Same size and shape in every
   case. Decorative: the name is always next to it (the picture's alt is the name all the same). */
import type { ProjectOut } from "../api/types";
import { Icon } from "./Icon";

export function ProjectMark({ project }: { project: Pick<ProjectOut, "key" | "color" | "icon"> & { imageUrl?: string | null; name?: string } }) {
  return (
    <span className="project-mark" data-tone={project.color ?? undefined} data-image={project.imageUrl ? "" : undefined} aria-hidden="true">
      {project.imageUrl ? <img src={project.imageUrl} alt={project.name ?? ""} width={128} height={128} loading="lazy" decoding="async" /> : project.icon ? <Icon name={project.icon} /> : project.key.slice(0, 2)}
    </span>
  );
}
