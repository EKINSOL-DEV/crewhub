/* "New milestone" (CL-37): a Card with a title Field, an optional target date Field and one primary Button. */
import { useRef, useState } from "react";
import { ApiError } from "../../api/client";
import { useT } from "../../i18n";
import { Button, Card, Field } from "../primitives";
import { useToast } from "../Toast";
import { useCreateMilestone } from "../../api/milestones";

export function NewMilestone({ slug }: { slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const create = useCreateMilestone(slug);
  const [title, setTitle] = useState("");
  const [date, setDate] = useState("");
  const [error, setError] = useState<string | null>(null);
  const titleRef = useRef<HTMLInputElement>(null);
  const submit = () => {
    const name = title.trim();
    if (!name) return setError(t("milestones.new.titleRequired"));
    setError(null);
    create.mutate(
      { title: name, ...(date ? { targetDate: date } : {}) },
      {
        onSuccess: (data) => {
          setTitle("");
          setDate("");
          toast(t("milestones.new.done", { key: data.milestone.key }));
          titleRef.current?.focus();
        },
        onError: (e) => (e instanceof ApiError && e.code === "validation_error" ? setError(t("milestones.new.invalid")) : toastError(e)),
      },
    );
  };
  return (
    <Card data-testid="new-milestone">
      <Card.Header title={t("milestones.new")} headingLevel={2} />
      <Card.Body>
        <form
          className="milestone-new"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <Field ref={titleRef} className="milestone-new-title" label={t("milestones.new.title")} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} placeholder={t("milestones.new.placeholder")} error={error ?? undefined} />
          <Field label={t("milestones.new.date")} type="date" value={date} onChange={(e) => setDate(e.target.value)} hint={t("milestones.new.optional")} />
          <Field control="custom" spacer>
            <Button type="submit" variant="primary" disabled={create.isPending}>
              {t("milestones.new.create")}
            </Button>
          </Field>
        </form>
      </Card.Body>
    </Card>
  );
}
