/* The hello plugin's screens (CL-259): a project tab (the greeting: a Field and a Button, and a card that explains how a plugin works) and a
   ticket card (the greeting and a Button that adds it as a comment). Everything it imports comes from the SDK; its words are in ../i18n/en.json.
   The SDK has no text, heading or list primitive: the explanation uses plain p, h3 and ul with the kit's own classes (`stack`, `muted`, `mono`). */
import {
  Button,
  Card,
  Field,
  useMutation,
  useQuery,
  useQueryClient,
  useState,
  type PluginSdk,
  type PluginWeb,
  type ProjectTabProps,
  type TicketCardProps,
} from "@crewhub/plugin-sdk";

interface Greeting {
  text: string;
}

function useGreeting({ sdk, slug }: Pick<ProjectTabProps, "sdk" | "slug">) {
  const key = ["plugin", sdk.id, "greeting", slug];
  const query = useQuery({ queryKey: key, queryFn: () => sdk.api.get<Greeting>(`/projects/${slug}/greeting`) });
  return { key, query };
}

function GreetingTab({ sdk, slug }: ProjectTabProps) {
  const qc = useQueryClient();
  const { key, query } = useGreeting({ sdk, slug });
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? query.data?.text ?? "";
  const save = useMutation({
    mutationFn: (value: string) => sdk.api.put<Greeting>(`/projects/${slug}/greeting`, { text: value }),
    onSuccess: (saved) => {
      qc.setQueryData(key, saved);
      setDraft(null);
    },
  });
  return (
    <div className="stack">
    <Card as="section" aria-labelledby="hello-title" data-testid="hello-tab">
      <Card.Header title={sdk.t("title")} titleId="hello-title" />
      <Card.Body className="stack">
        <p className="muted">{sdk.t("intro")}</p>
        <Field
          label={sdk.t("greeting.label")}
          value={text}
          maxLength={200}
          onChange={(e) => setDraft(e.target.value)}
          error={save.isError ? sdk.t("greeting.failed") : undefined}
          hint={save.isSuccess && draft === null ? sdk.t("greeting.saved") : undefined}
        />
        <div className="cluster">
          <Button onClick={() => save.mutate(text)} disabled={save.isPending || text.trim() === ""}>
            {sdk.t("greeting.save")}
          </Button>
        </div>
      </Card.Body>
    </Card>
    <HowItWorks sdk={sdk} />
    </div>
  );
}

/* The folder of this very plugin, file by file: the names are paths (code), the words are in the i18n file. */
const FOLDER: [string, string][] = [
  ["plugin.json", "how.folder.manifest"],
  ["plugin.py", "how.folder.routes"],
  ["migrations/", "how.folder.migrations"],
  ["web/index.tsx", "how.folder.web"],
  ["i18n/en.json", "how.folder.words"],
];

function HowItWorks({ sdk }: { sdk: PluginSdk }) {
  return (
    <Card as="section" aria-labelledby="hello-how-title" data-testid="hello-how">
      <Card.Header title={sdk.t("how.title")} titleId="hello-how-title" />
      <Card.Body className="stack">
        <section aria-labelledby="hello-how-folder">
          <h3 className="label" id="hello-how-folder">{sdk.t("how.folder.title")}</h3>
          <p className="muted">{sdk.t("how.folder.lead")} <span className="mono">plugins/hello/</span></p>
          <ul>
            {FOLDER.map(([file, words]) => (
              <li key={file}><span className="mono">{file}</span> <span className="muted">{sdk.t(words)}</span></li>
            ))}
          </ul>
        </section>
        <section aria-labelledby="hello-how-does">
          <h3 className="label" id="hello-how-does">{sdk.t("how.does.title")}</h3>
          <p className="muted">{sdk.t("how.does.tab")}</p>
          <p className="muted">{sdk.t("how.does.card")}</p>
        </section>
        <section aria-labelledby="hello-how-on">
          <h3 className="label" id="hello-how-on">{sdk.t("how.on.title")}</h3>
          <p className="muted">{sdk.t("how.on.text")}</p>
        </section>
        <section aria-labelledby="hello-how-can">
          <h3 className="label" id="hello-how-can">{sdk.t("how.can.title")}</h3>
          <p className="muted">{sdk.t("how.can.text")}</p>
        </section>
        <section aria-labelledby="hello-how-make">
          <h3 className="label" id="hello-how-make">{sdk.t("how.make.title")}</h3>
          <p className="muted">{sdk.t("how.make.text")} <span className="mono">docs/plugins.md</span></p>
        </section>
      </Card.Body>
    </Card>
  );
}

function GreetingCard({ sdk, slug, ticketRef }: TicketCardProps) {
  const { query } = useGreeting({ sdk, slug });
  const say = useMutation({ mutationFn: () => sdk.api.post(`/tickets/${ticketRef}/say-hello`) });
  return (
    <Card as="section" aria-labelledby="hello-card-title" data-testid="hello-card">
      <Card.Header title={sdk.t("ticket.title")} titleId="hello-card-title" headingLevel={3} />
      <Card.Body>
        <p>{sdk.t("greeting.current", { text: query.data?.text ?? "" })}</p>
        <Button size="sm" onClick={() => say.mutate()} disabled={say.isPending}>
          {sdk.t("ticket.say")}
        </Button>
        {say.isSuccess ? <p role="status">{sdk.t("ticket.said")}</p> : null}
        {say.isError ? <p role="alert">{sdk.t("ticket.failed")}</p> : null}
      </Card.Body>
    </Card>
  );
}

const hello: PluginWeb = {
  projectTabs: [{ id: "greeting", label: "tab", Component: GreetingTab }],
  ticketCards: [{ id: "greeting", Component: GreetingCard }],
};
export default hello;
