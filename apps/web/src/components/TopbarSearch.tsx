/* The top bar's search box (CL-112): tickets by key or by words, as result strips. The Menu in its combobox variant with the
   `search` options (design: SearchResults, SearchResultsStates). At least 2 characters; 200 ms after the last key the server is asked
   (`GET /api/tickets?q=`, 20 rows; a key typed in full is also asked for by its key, so it is on top even when it is not among
   the first 20). Enter or a click opens the ticket, Escape closes the list (a second one clears the text), Tab and a press outside
   close it. A phone shows the box over the whole top bar (`wide`). */
import { useTopbarSearch } from "../api/tickets";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { useT } from "../i18n";
import { Button, Chip, Menu } from "./primitives";
import { Icon } from "./Icon";
import { useDebounced, type PickedTicket } from "./ticket/TicketPicker";
import { parseTicketQuery, rankTickets } from "./ticket/ticket-query";

export const SEARCH_MIN = 2;
export const SEARCH_SHOWN = 20;
const DEBOUNCE_MS = 200;

export function TopbarSearch({ wide, onClose }: { wide?: boolean; onClose?: () => void }) {
  const { t } = useT();
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const asked = useDebounced(text, DEBOUNCE_MS);
  const long = text.trim().length >= SEARCH_MIN;
  const found = useTopbarSearch(asked, SEARCH_MIN, SEARCH_SHOWN);
  const query = parseTicketQuery(asked, "");
  const listing = long && asked.trim().length >= SEARCH_MIN;
  const busy = long && (text.trim() !== asked.trim() || (listing && (found.isPending || found.isPlaceholderData) && !found.isError));
  const ranked = listing && found.data ? rankTickets(found.data, query) : [];
  const more = ranked.length > SEARCH_SHOWN;
  const rows = ranked.slice(0, SEARCH_SHOWN);
  const exact = query?.kind === "key" && rows[0]?.key === query.key;
  const open = (r: PickedTicket) => {
    setText("");
    onClose?.();
    void navigate(`/t/${r.key}`);
  };
  const toItem = (r: PickedTicket, isExact = false) => ({
    value: r.id, label: r.key, hint: r.title, exact: isExact,
    trail: <Chip.Status value={r.status} resolution={r.resolution} />,
    onSelect: () => open(r),
  });
  const items = exact
    ? [{ group: t("search.exact") }, toItem(rows[0], true), ...(rows.length > 1 ? [{ group: t("search.more") }, ...rows.slice(1).map((r) => toItem(r))] : [])]
    : rows.map((r) => toItem(r));

  let note: ReactNode;
  let status: string | undefined;
  let error = false;
  if (!long) {
    if (text.trim()) {
      note = (<><Icon name="search" size="sm" /><span>{t("search.idle")}</span><span className="notice-hint">{t("search.idleHint")}</span></>);
      status = t("search.idle");
    }
  } else if (rows.length) {
    status = rows.length === 1 ? t("search.count.one") : t("search.count", { n: rows.length });
  } else if (busy) status = t("search.searching");
  else if (listing && found.isError) {
    error = true;
    status = t("search.error");
    note = (<><Icon name="alert" size="sm" /><span>{t("search.error")}</span><span className="notice-hint">{t("search.errorHint")}</span><Button size="sm" onClick={() => void found.refetch()}>{t("search.retry")}</Button></>);
  } else if (listing) {
    status = t("search.none", { text: text.trim() });
    note = (<><Icon name="search" size="sm" /><span>{t("search.none", { text: text.trim() })}</span><span className="notice-hint">{t("search.noneHint")}</span></>);
  }
  const foot = rows.length ? (<><span>{more ? t("search.cut", { n: SEARCH_SHOWN }) : rows.length === 1 ? t("search.count.one") : t("search.count", { n: rows.length })}</span>{wide ? null : <span className="menu-keys">{t("search.keys")}</span>}</>) : null;

  return (
    <Menu
      trigger="combobox"
      field={{ label: t("topbar.search"), hideLabel: true, placeholder: t("topbar.searchPlaceholder"), size: "sm", id: "q", maxLength: 200 }}
      name={t("search.list")}
      text={text}
      onText={setText}
      busy={busy}
      status={status}
      items={items}
      search={{ foot, note, error, busyLabel: t("search.searching"), clearOnEscape: true, wide, onEscape: wide ? onClose : undefined }}
    />
  );
}
