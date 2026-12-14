/* The pictures' api module: the owner's picture of a project (its icon) or of an agent (instead of the letter): PUT and DELETE `/api/projects/{slug}/image` and
   `/api/agents/{name}/image`. The server takes a PNG, JPEG or WebP of at most 1 MB and says why in one sentence when it refuses; only the owner's own session may write. */
import { api } from "./client";

export type PictureKind = "project" | "agent";

const picturePath = (kind: PictureKind, name: string) => `/api/${kind}s/${encodeURIComponent(name)}/image`;

/** Uploads the file as the picture; the answer is the stored image's address. */
export function putPicture(kind: PictureKind, name: string, file: File) {
  const form = new FormData();
  form.append("file", file);
  return api.put<{ imageUrl: string }>(picturePath(kind, name), form);
}

export const deletePicture = (kind: PictureKind, name: string) => api.del<void>(picturePath(kind, name));
