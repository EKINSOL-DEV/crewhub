/* "New milestone" on a phone (CL-474 slice 9): the desktop page's always-open form becomes a CardSheet behind the app bar's +. The same fields, the same validation
   messages and the same create action (useCreateMilestone) as components/milestones/NewMilestone. */
import { useState } from "react";
import { ApiError } from "../api/client";
import { useCreateMilestone } from "../api/milestones";
import { Button, Field } from "../components/primitives";
import { useToast } from "../components/Toast";
import { useT } from "../i18n";
import { CardSheet } from "./CardSheet";

export function NewMilestoneSheet({ slug, opener, onClose }: { slug: string; opener: HTMLElement | null; onClose: () => void }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const create = useCreateMilestone(slug);
  const [title, setTitle] = useState("");
  const [date, setDate] = useState("");
  const [error, setError] = useState<string | null>(null);
  const submit = () => {
    const name = title.trim();
    if (!name) return setError(t("milestones.new.titleRequired"));
    setError(null);
    create.mutate(
      { title: name, ...(date ? { targetDate: date } : {}) },
      {
        onSuccess: (data) => {
          toast(t("milestones.new.done", { key: data.milestone.key }));
          onClose();
        },
        onError: (e) => (e instanceof ApiError && e.code === "validation_error" ? setError(t("milestones.new.invalid")) : toastError(e)),
      },
    );
  };
  return (
    <CardSheet
      title={t("milestones.new")}
      onClose={onClose}
      opener={opener}
      footer={<>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={create.isPending} onClick={submit}>{t("milestones.new.create")}</Button>
      </>}
    >
      <form className="phone-sheet-body" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <Field label={t("milestones.new.title")} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} placeholder={t("milestones.new.placeholder")} error={error ?? undefined} autoFocus />
        <Field label={t("milestones.new.date")} type="date" value={date} onChange={(e) => setDate(e.target.value)} hint={t("milestones.new.optional")} />
      </form>
    </CardSheet>
  );
}
