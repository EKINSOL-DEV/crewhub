/* CL-474 slice 5: New ticket on a phone (under 40rem). The page (pages/NewTicket.tsx) keeps ALL the state, the hooks and the create action and hands them in:
   this is only the other layout of the same form. The title comes first; project, kind, priority, status, assignee and milestone are chips that each open a
   card-sheet with their choices; the editor's toolbar is one row that scrolls sideways (newticket-phone.css). Tokens only. */
import { useState, type FormEvent, type RefObject } from "react";
import type { Kind, LinkMatch, Priority, RuleOut, Status } from "../../api/types";
import { KINDS, PRIORITIES } from "../../api/types";
import { Icon, type IconName } from "../../components/Icon";
import { Button, Chip, Field } from "../../components/primitives";
import { FormActions } from "../flow";
import { kitPriority, kitStatus } from "../../components/primitives/Chip";
import RichTextEditor, { type RichDoc } from "../../components/richtext/RichTextEditor";
import type { EditorTemplate } from "../../components/richtext/templateInsert";
import { AdvancedRules } from "../../components/rules/AdvancedRules";
import type { Values } from "../../components/rules/ruleModel";
import { TicketLinkChip } from "../../components/ticket/LinkChip";
import { MissingHint, ticketChecks } from "../../components/MissingHint";
import { useT } from "../../i18n";
import { CardSheet, ChoiceList, type Choice } from "../CardSheet";
import "./newticket-phone.css";

export interface PhoneLink {
  text: string;
  matches: LinkMatch[];
}

export interface NewTicketPhoneProps {
  submit: (e: FormEvent) => void;
  cancel: () => void;
  pending: boolean;
  uploading: boolean;
  projects: readonly { slug: string; name: string; lead?: { id: string; displayName: string } | null }[];
  project: string;
  onProject: (slug: string) => void;
  title: string;
  setTitle: (v: string) => void;
  titleRef: RefObject<HTMLInputElement | null>;
  kind: Kind;
  setKind: (k: Kind) => void;
  priority: Priority;
  setPriority: (p: Priority) => void;
  status: Status;
  setStatus: (s: Status) => void;
  held: boolean;
  assignee: string;
  setAssignee: (id: string) => void;
  people: readonly { id: string; displayName: string }[];
  milestonesOn: boolean;
  milestone: string;
  setMilestone: (id: string) => void;
  milestones: readonly { id: string; key: string; title: string }[];
  body: RichDoc | null;
  setBody: (b: RichDoc) => void;
  templates: EditorTemplate[];
  onTemplate: (key: string) => void;
  onUploadingChange: (on: boolean) => void;
  linkText: string;
  setLinkText: (v: string) => void;
  addLink: () => void;
  links: readonly PhoneLink[];
  removeLink: (i: number) => void;
  linkTypes: React.ComponentProps<typeof TicketLinkChip>["types"];
  ruleList: readonly RuleOut[];
  ruleValues: Values;
  projectValues: Values;
  overriddenCount: number;
  onRuleChange: (key: string, value: Values[string]) => void;
  advancedOpen: boolean;
  setAdvancedOpen: (open: boolean) => void;
  overrideBlockedText: string | null;
  another: boolean;
  onAnother: (on: boolean) => void;
}

export function NewTicketPhone({ titleRef, ...p }: NewTicketPhoneProps) {
  const { t } = useT();
  /* Which sheet is open: the one chip that was pressed. */
  const [shown, setShown] = useState<{ id: string; opener: HTMLElement } | null>(null);
  const open = shown?.id ?? null;
  const setOpen = (id: string | null, opener?: HTMLElement) => setShown(id && opener ? { id, opener } : null);
  const priorityChoices: Choice[] = PRIORITIES.map((x) => ({ value: x, label: t(`priority.${x}`), icon: `pr-${kitPriority(x)}` as IconName }));
  const statusChoices: Choice[] = (["backlog", "planned"] as const).map((x) => ({ value: x, label: t(`status.${x}`), icon: `st-${kitStatus(x)}` as IconName }));
  const shownStatus: Status = p.held ? "backlog" : p.status;
  const lead = p.projects.find((x) => x.slug === p.project)?.lead;
  const assignee = p.people.find((x) => x.id === p.assignee);
  const chip = (id: string, label: string, icon: IconName | null, text: string, extra?: { disabled?: boolean; empty?: boolean }) => (
    <button type="button" className="chip chip-menu" data-empty={extra?.empty ? "" : undefined} aria-haspopup="dialog" aria-disabled={extra?.disabled || undefined} aria-label={`${label}: ${text}`} onClick={(e) => !extra?.disabled && setOpen(id, e.currentTarget)}>
      {icon ? <Icon name={icon} /> : null}
      <span>{text}</span>
      <Icon name="chevron-down" className="menu-caret" />
    </button>
  );
  const milestone = p.milestones.find((m) => m.id === p.milestone);
  /* The sheet of the chip that was pressed: its title, its choices, the chosen value and what picking does. */
  const sheets: Record<string, { title: string; choices: readonly Choice[]; value: string; onPick: (v: string) => void }> = {
    project: { title: t("ticket.new.project"), choices: p.projects.map((x) => ({ value: x.slug, label: x.name })), value: p.project, onPick: p.onProject },
    kind: { title: t("ticket.new.kind"), choices: KINDS.map((k) => ({ value: k, label: t(`kind.${k}`) })), value: p.kind, onPick: (v) => p.setKind(v as Kind) },
    priority: { title: t("ticket.new.priority"), choices: priorityChoices, value: p.priority, onPick: (v) => p.setPriority(v as Priority) },
    status: { title: t("ticket.new.status"), choices: statusChoices, value: p.status, onPick: (v) => p.setStatus(v as Status) },
    assignee: {
      title: t("ticket.new.assignee"),
      choices: [
        { value: "", label: t("ticket.new.assigneeDefault") },
        ...(lead ? [{ value: lead.id, label: t("ticket.new.assignLead", { lead: lead.displayName }) }] : []),
        ...p.people.filter((x) => x.id !== lead?.id).map((x) => ({ value: x.id, label: x.displayName })),
      ],
      value: p.assignee,
      onPick: p.setAssignee,
    },
    milestone: { title: t("ticket.new.milestone"), choices: [{ value: "", label: t("ticket.new.milestoneNone") }, ...p.milestones.map((m) => ({ value: m.id, label: `${m.key} · ${m.title}` }))], value: p.milestone, onPick: p.setMilestone },
  };
  const sheet = sheets[open ?? "project"];
  return (
    <main className="page new-ticket new-ticket-phone" data-testid="page-newticket">
      <form className="stack nt-phone-form" onSubmit={p.submit}>
        <Field
          label={t("ticket.new.titleLabel")}
          hideLabel
          id="nt-title"
          ref={titleRef}
          required
          maxLength={200}
          value={p.title}
          placeholder={t("ticket.new.titlePlaceholder")}
          onChange={(e) => p.setTitle(e.target.value)}
          className="nt-title"
        />
        <div className="nt-chips">
          {chip("project", t("ticket.new.project"), "folder", p.projects.find((x) => x.slug === p.project)?.name ?? t("ticket.new.projectPlaceholder"), { empty: !p.project })}
          {chip("kind", t("ticket.new.kind"), null, t(`kind.${p.kind}`))}
          {chip("priority", t("ticket.new.priority"), `pr-${kitPriority(p.priority)}` as IconName, t(`priority.${p.priority}`))}
          {chip("status", t("ticket.new.status"), `st-${kitStatus(shownStatus)}` as IconName, t(`status.${shownStatus}`), { disabled: p.held })}
          {chip("assignee", t("ticket.new.assignee"), "user", assignee?.displayName ?? t("ticket.new.assigneeShort"))}
          {p.milestonesOn ? chip("milestone", t("ticket.new.milestone"), null, milestone ? milestone.key : t("ticket.new.milestoneNone")) : null}
        </div>
        {p.held ? <span className="hint">{t("ticket.new.milestoneHint")}</span> : null}

        <Field control="custom" labelId="nt-body-label" label={t("ticket.new.body")}>
          <div className="editor">
            <div className="editor-content" role="group" aria-labelledby="nt-body-label">
              <RichTextEditor profile="ticket" value={p.body} onChange={p.setBody} onTemplate={p.onTemplate} placeholder={t("ticket.new.bodyPlaceholder")} templates={p.templates} onUploadingChange={p.onUploadingChange} />
            </div>
          </div>
        </Field>

        <Field control="custom">
          <div className="link-add link-add-labelled">
            <Field
              className="grow"
              size="sm"
              label={t("ticket.new.links")}
              id="nt-link"
              value={p.linkText}
              placeholder={t("ticket.links.placeholder")}
              onChange={(e) => p.setLinkText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  p.addLink();
                }
              }}
            />
            <Button size="sm" disabled={!p.linkText.trim()} onClick={p.addLink}>{t("ticket.links.addButton")}</Button>
          </div>
          {p.links.length > 0 ? (
            <ul className="new-links link-list" data-testid="new-links">
              {p.links.map((l, i) => (
                <li key={`${l.text}-${i}`} className="new-link">
                  {l.matches.length === 0 ? <Chip.Link type="url" title={l.text} /> : null}
                  {l.matches.map((m) => (
                    <TicketLinkChip key={`${m.type}-${m.ref}`} link={{ type: m.type, ref: m.ref, url: m.url, title: null, status: null }} types={p.linkTypes} />
                  ))}
                  <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" size="sm" />} aria-label={t("ticket.new.removeLink", { text: l.text })} onClick={() => p.removeLink(i)} />
                </li>
              ))}
            </ul>
          ) : null}
        </Field>

        {p.ruleList.length > 0 ? (
          <AdvancedRules rules={p.ruleList} values={p.ruleValues} projectValues={p.projectValues} count={p.overriddenCount} open={p.advancedOpen} onOpenChange={p.setAdvancedOpen} onChange={p.onRuleChange} />
        ) : null}

        <div className="nt-actions">
          {p.overrideBlockedText ? <span className="hint" role="status" data-testid="advanced-blocked">{p.overrideBlockedText}</span> : null}
          <Field control="checkbox" label={t("ticket.new.another")} id="nt-another" checked={p.another} onChange={(e) => p.onAnother(e.target.checked)} />
        </div>
        <FormActions label={t("ticket.new.title")} hint={<MissingHint checks={ticketChecks(p.title, p.uploading)} />}>
          <Button onClick={p.cancel}>{t("ticket.new.cancel")}</Button>
          <Button variant="primary" type="submit" disabled={p.pending || p.uploading || !p.title.trim() || !p.projects.some((project) => project.slug === p.project) || !!p.overrideBlockedText}>
            {t(p.pending ? "ticket.new.creating" : "ticket.new.create")}
          </Button>
        </FormActions>
      </form>

      {open ? (
        <CardSheet title={sheet.title} opener={shown?.opener} onClose={() => setOpen(null)}>
          <ChoiceList title={sheet.title} choices={sheet.choices} value={sheet.value} onPick={(v) => { sheet.onPick(v); setOpen(null); }} />
        </CardSheet>
      ) : null}
    </main>
  );
}
