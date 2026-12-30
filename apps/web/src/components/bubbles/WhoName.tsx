/* CL-949: the name at the top of a chat. While the agent asks something its fixed name stands first (`nameNow`), and that part is never cut: with too little room only the
   shown name behind it gets shorter, down to nothing. */
export function WhoName({ id, name }: { id: string; name: string }) {
  if (name !== id && !name.startsWith(`${id} (`)) return <>{name}</>;
  return <span className="who-name"><span className="who-fixed">{id}</span><span className="who-shown">{name.slice(id.length)}</span></span>;
}
