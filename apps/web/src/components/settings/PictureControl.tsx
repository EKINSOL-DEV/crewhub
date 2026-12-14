/* CL-583 / CL-584: the owner's picture of a project (its icon) or of an agent (instead of the letter): the current mark, then Upload (or
   Change, when one is set) and Remove. One road for both: PUT/DELETE /api/projects/{slug}/image and /api/agents/{name}/image. The server
   takes a PNG, JPEG or WebP of at most 1 MB and says why in one sentence when it refuses; only the owner's own session may write, so for
   anybody else the buttons are disabled. Built from the existing Button; the mark itself is the project's or the agent's own. */
import { agentKeys, projectKeys } from "../../api/keys";
import { useRef, type ReactNode } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { deletePicture, putPicture } from "../../api/pictures";
import { useT } from "../../i18n";
import { Button } from "../primitives";
import { useSession } from "../../state/session";
import { useToast } from "../Toast";
import "./picture.css";

const MAX_BYTES = 1024 * 1024;

export function PictureControl({ kind, name, label, imageUrl, mark, disabled }: { kind: "project" | "agent"; name: string; label: string; imageUrl: string | null | undefined; mark: ReactNode; disabled?: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const qc = useQueryClient();
  const { isOwner } = useSession();
  const locked = disabled || !isOwner; // the server lets only the owner's own session write; the buttons say so up front
  const input = useRef<HTMLInputElement>(null);
  const done = () => {
    void qc.invalidateQueries({ queryKey: kind === "project" ? projectKeys.all : agentKeys.all });
    void qc.invalidateQueries({ queryKey: agentKeys.inventory });
  };
  const put = useMutation({
    mutationFn: (file: File) => putPicture(kind, name, file),
    onSuccess: () => { done(); toast(t("picture.saved")); },
    onError: toastError,
  });
  const del = useMutation({
    mutationFn: () => deletePicture(kind, name),
    onSuccess: () => { done(); toast(t("picture.removed")); },
    onError: toastError,
  });
  const busy = put.isPending || del.isPending;
  function pick(file: File | undefined) {
    if (input.current) input.current.value = "";
    if (!file) return;
    if (file.size > MAX_BYTES) { toast(t("picture.tooBig")); return; }
    put.mutate(file);
  }
  return (
    <div className="picture-control" role="group" aria-label={label} data-testid={`picture-${kind}`}>
      <span className="picture-label">{label}</span>
      <div className="picture-row">
        {mark}
        <Button size="sm" disabled={locked || busy} onClick={() => input.current?.click()}>{t(imageUrl ? "picture.change" : "picture.upload")}</Button>
        {imageUrl ? <Button size="sm" variant="danger" disabled={locked || busy} onClick={() => del.mutate()}>{t("picture.remove")}</Button> : null}
      </div>
      <input ref={input} type="file" accept="image/png,image/jpeg,image/webp" hidden tabIndex={-1} aria-hidden="true" data-testid={`picture-${kind}-input`} onChange={(e) => pick(e.target.files?.[0])} />
      <p className="hint">{t(isOwner ? "picture.hint" : "picture.ownerOnly")}</p>
    </div>
  );
}
