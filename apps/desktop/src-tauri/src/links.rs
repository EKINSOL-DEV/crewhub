//! CL-417: what the shell does with a link that is NOT one of its own pages. The window shows only its own pages (`allowed` in main.rs, the CL-321/333 rules: the bundled pages and
//! the current loopback port). Everything else a person clicks, and every new-window request (`target=_blank`, `window.open`), goes through ONE decision, `decide`: only an `http`
//! or `https` URL of an OUTSIDE origin goes to the person's DEFAULT browser through the system opener, never into the app's window. Everything else is refused and logged with a
//! fixed word: `mailto:`, `file:`, `javascript:`, `data:`, a custom scheme (`not-web`), and any address the app itself serves or holds (`own-origin`: scheme http or https, any loopback name
//! (`localhost`, `127.x.y.z`, `::1`) and the current port or any port the shell still holds, CL-333), which must never be handed to the system. The URL is handed over exactly as the webview reports it (`Url::as_str`): no rewriting, no added or
//! dropped part. Pure functions, no process: the opener itself is `open_in_browser` in main.rs.

/// What happens to a URL that is not shown in the window.
#[derive(Debug, PartialEq, Eq)]
pub enum Link {
    /// Handed to the default browser.
    Browser,
    /// Refused (logged by the caller) with a fixed word.
    Refuse(&'static str),
}

/// A name for this machine's loopback: `localhost` (also with the trailing dot), any `127.x.y.z`, and `::1`. The webview's own parser has already lower-cased the name and written a
/// numeric host in its plain form (`http://2130706433/` is `127.0.0.1`); an IPv6 host comes in brackets.
fn is_loopback_host(host: &str) -> bool {
    let name = host.strip_suffix('.').unwrap_or(host);
    if name.eq_ignore_ascii_case("localhost") {
        return true;
    }
    if let Some(v6) = name.strip_prefix('[').and_then(|rest| rest.strip_suffix(']')) {
        return v6.parse::<std::net::Ipv6Addr>().is_ok_and(|addr| addr.is_loopback());
    }
    name.parse::<std::net::Ipv4Addr>().is_ok_and(|addr| addr.is_loopback())
}

/// The app's own server, however it is written: scheme http OR https, a loopback host (above) and a port the app owns (`own`: the current port, or one the shell holds). The port of
/// `http://localhost/` is 80 and of `https://localhost/` 443 (`port_or_known_default`).
fn is_own_origin(url: &tauri::Url, own: &dyn Fn(u16) -> bool) -> bool {
    matches!(url.scheme(), "http" | "https") && url.host_str().is_some_and(is_loopback_host) && url.port_or_known_default().is_some_and(own)
}

/// The decision, for a navigation AND for a new-window request. `http` and `https` with a host go to the browser unless the address is the app's own; every other scheme is refused.
/// This is ALL the policy: the guard in guards.rs reads this text.
pub fn decide(url: &tauri::Url, own: &dyn Fn(u16) -> bool) -> Link {
    match url.scheme() {
        "http" | "https" if url.host_str().is_some_and(|host| !host.is_empty()) => {
            if is_own_origin(url, own) {
                Link::Refuse("own-origin")
            } else {
                Link::Browser
            }
        }
        _ => Link::Refuse("not-web"),
    }
}

/// What the log may say about a link the person clicked (CL-439): the scheme, and for http(s) the HOST and port ONLY (never the path, the query or the fragment: a path can name a private repository,
/// a page or a code); for every other scheme only the scheme (a mail address or a file path is the person's).
pub fn described(url: &tauri::Url) -> String {
    match url.scheme() {
        "http" | "https" => format!("{}://{}{}", url.scheme(), url.host_str().unwrap_or(""), url.port().map(|port| format!(":{port}")).unwrap_or_default()),
        other => format!("{other}:"),
    }
}

/// What the log may say about a page of the app's OWN window (CL-439): the origin and the FIRST path segment, every later segment `…`, never the query or the fragment (a project slug, a ticket key or a
/// search term sit there), e.g. `http://127.0.0.1:8091/p/…`.
pub fn window_described(url: &tauri::Url) -> String {
    let origin = described(url);
    if !matches!(url.scheme(), "http" | "https") {
        return origin;
    }
    let mut segments = url.path_segments().map(|parts| parts.filter(|part| !part.is_empty()).collect::<Vec<_>>()).unwrap_or_default().into_iter();
    match (segments.next(), segments.next()) {
        (None, _) => format!("{origin}/"),
        (Some(first), None) => format!("{origin}/{first}"),
        (Some(first), Some(_)) => format!("{origin}/{first}/…"),
    }
}

#[cfg(test)]
mod tests {
    use super::{decide, described, window_described, Link};

    fn url(text: &str) -> tauri::Url {
        tauri::Url::parse(text).unwrap()
    }

    /// The app serves on 8091 and still holds 8092 (a port it left, CL-333).
    fn own(port: u16) -> bool {
        port == 8091 || port == 8092
    }

    #[test]
    fn only_http_and_https_of_an_outside_origin_go_to_the_browser() {
        for handed in ["http://127.0.0.1:8000/hello.html", "http://127.0.0.1:9999/", "http://localhost:8000/x", "https://example.com/a?b=c#d", "http://127.0.0.1/", "http://[::1]:9999/", "http://192.168.1.5:8091/", "http://example.com:8091/"] {
            assert_eq!(decide(&url(handed), &own), Link::Browser, "{handed}");
        }
        for refused in ["file:///etc/passwd", "javascript:alert(1)", "about:blank", "data:text/html,hi", "tauri://localhost/index.html", "crewhub://open", "ftp://example.com/x", "blob:https://example.com/1", "vnd.x-app:thing"] {
            assert_eq!(decide(&url(refused), &own), Link::Refuse("not-web"), "{refused}");
        }
    }

    #[test]
    fn mailto_is_refused_it_never_reaches_the_system_opener() {
        for mail in ["mailto:someone@example.com", "mailto:a@b.c?subject=hi", "mailto:"] {
            assert_eq!(decide(&url(mail), &own), Link::Refuse("not-web"), "{mail}");
        }
    }

    #[test]
    fn the_apps_own_origin_is_refused_for_a_new_window_and_a_navigation_alike() {
        // the same function judges both: the current port and every held port are the app's, whatever the path, query or fragment
        // ... and however the loopback host is written, and with either scheme
        for ours in [
            "http://127.0.0.1:8091/login", "http://127.0.0.1:8091/", "http://127.0.0.1:8092/x?y=1#z", "http://localhost:8091/x", "https://127.0.0.1:8091/", "http://[::1]:8091/",
            "https://[::1]:8092/", "http://LOCALHOST:8091/", "http://localhost.:8091/", "http://127.0.0.2:8091/", "http://127.1.2.3:8092/", "http://2130706433:8091/",
        ] {
            assert_eq!(decide(&url(ours), &own), Link::Refuse("own-origin"), "{ours}");
        }
        assert_eq!(decide(&url("http://127.0.0.1:8093/"), &own), Link::Browser); // another loopback port is an outside origin
        assert_eq!(decide(&url("http://localhost:8000/"), &own), Link::Browser);
        assert_eq!(decide(&url("http://[::1]:8000/"), &own), Link::Browser);
    }

    #[test]
    fn the_url_is_handed_over_exactly_as_the_webview_reports_it() {
        let reported = url("https://example.com/a%20b?x=1&y=%2F#frag");
        assert_eq!(reported.as_str(), "https://example.com/a%20b?x=1&y=%2F#frag"); // what open_in_browser passes: no href rewriting
    }

    #[test]
    fn the_log_never_holds_a_path_a_query_a_fragment_or_a_mail_address() {
        assert_eq!(described(&url("https://example.com/a?code=secret#frag")), "https://example.com");
        assert_eq!(described(&url("https://github.com/acme/private-repo/pull/12")), "https://github.com"); // CL-439: a path can name a private repository
        assert_eq!(described(&url("http://127.0.0.1:18097/hello.html?code=SECRETQ")), "http://127.0.0.1:18097"); // the port stays: it names the origin
        assert_eq!(described(&url("mailto:someone@example.com")), "mailto:");
        assert_eq!(described(&url("file:///etc/passwd")), "file:");
    }

    #[test]
    fn a_page_of_the_apps_own_window_is_logged_by_its_first_segment_only() {
        assert_eq!(window_described(&url("http://127.0.0.1:8091/")), "http://127.0.0.1:8091/");
        assert_eq!(window_described(&url("http://127.0.0.1:8091/start")), "http://127.0.0.1:8091/start");
        assert_eq!(window_described(&url("http://127.0.0.1:8091/p/crewhub-loops/board?q=secret+words#code")), "http://127.0.0.1:8091/p/…");
        assert_eq!(window_described(&url("http://127.0.0.1:8091/t/CL-12/")), "http://127.0.0.1:8091/t/…");
        assert_eq!(window_described(&url("tauri://localhost/index.html")), "tauri:");
    }
}
