/* A list of actions or moves: the name a person reads, and in small text under it what it holds when the name leaves something out. */
interface Props {
  title: string;
  ids: string[];
  words?: (id: string) => string;
  details?: (id: string) => string | undefined;
}

export function ActionNames({ title, ids, words = (id) => id, details = () => undefined }: Props) {
  if (ids.length === 0) return null;
  return (
    <div>
      <h4 className="help-group-title">{title}</h4>
      <ul>{ids.map((id) => {
        const detail = details(id);
        return <li key={id}>{words(id)}{detail ? <div className="hint">{detail}</div> : null}</li>;
      })}</ul>
    </div>
  );
}
