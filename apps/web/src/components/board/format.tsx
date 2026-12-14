/* Small shared helpers: {token} interpolation into React nodes, the day key (relative times are in lib/time.ts). */
import { Fragment, type ReactNode } from "react";

/* Replaces {token} in a translated string by nodes; unknown tokens stay as text. */
export function fillNodes(text: string, nodes: Record<string, ReactNode>): ReactNode[] {
  return text.split(/(\{\w+\})/).map((part, i) => {
    const name = /^\{(\w+)\}$/.exec(part)?.[1];
    return <Fragment key={i}>{name && name in nodes ? nodes[name] : part}</Fragment>;
  });
}

export const dayKey = (iso: string) => new Date(iso).toDateString();
