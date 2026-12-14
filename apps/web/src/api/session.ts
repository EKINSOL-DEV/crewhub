/* The one gate every query waits for: a signed-in session. It lives in api/ so the api modules do not import from components/. */
import { useSession } from "../state/session";

/* Every query of the board and dashboard waits for a signed-in session: after a session loss nothing may refetch
   (the shell is on its way to /login and a late 401 would only repeat the loss). */
export const useAuthed = () => useSession().status === "authed";
