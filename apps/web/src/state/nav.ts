/* The router lives below the providers, so code outside a component (a notification click) reaches it through this:
   AppShell registers `useNavigate` here while it is mounted. */
type Navigate = (to: string) => void;
let navigate: Navigate | null = null;

export function setNavigator(fn: Navigate | null) {
  navigate = fn;
}

/** Client-side navigation when the router is up, a plain load otherwise. */
export function goTo(to: string) {
  if (navigate) navigate(to);
  else window.location.assign(to);
}
