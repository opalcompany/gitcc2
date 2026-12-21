"""Remote URLs: which transport they use, whether it is allowed, and whether they
carry credentials. See CLAUDE.md §3 (protocol whitelist, no credentials in URLs).

Pure functions (no I/O, no GTK), shared by the runner (the `-c protocol.*` options),
the URL validation of typed URLs (init_ops.check_remote_url), the Repo facade
(refuses network commands for a remote with a blocked protocol) and the widgets
(warnings in the identity/remote box).
"""

from __future__ import annotations

import re

from gitcc import config

# Always allowed: SSH (with the user's keys) and local folders (`file`). `user`:
# allowed for commands the user starts, refused when git reaches it indirectly
# (submodules). https is off unless the user turns it on ("https" in the console bar,
# settings.json "allow_https"): it brings certificate authorities, proxies, redirects
# and passwords into play, which SSH keys do not need.
ALWAYS_ALLOWED = ("ssh",)
_https_allowed = False

# Redaction (moved from runner.py, security audit 2026-12-21: trust.py shows
# configuration keys and values too, and imports this module, not the runner).
# User-info runs up to the *last* '@' before the path: git (like curl) accepts
# "https://u:p@ss@host/", and stopping at the first '@' would leave "ss" visible.
_URL_USERINFO = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<userinfo>[^/?#\s]+)@")
# scp-style "a:b@c:path": git connects to "a" (everything before the first ':'), so
# "b" may be a mistyped password and "c" a host that is not the one used. Shown as
# "a:***:path": the real host stays visible, the rest is hidden (milestone 24 audit,
# C1: "evil.com:x@github.com:me/app.git" must never read as github.com). Such a URL is
# never contacted (urls.ambiguous_host). Same last-'@' rule as above.
_SCP_PASSWORD = re.compile(r"(?<![\w.:/@-])(?P<user>[A-Za-z0-9._-]+):(?P<password>[^\s/@]*(?:@[^\s/@]*)*)"
                           r"@(?P<host>[A-Za-z0-9.-]+:)")


def redact(text: str) -> str:
    """Hide credentials in URLs.

    http(s): the whole user-info part (tokens are often passed as user name).
    Other schemes (ssh://git@host): only a password after ':' is hidden.
    scp-style a:b@c:path: everything after the real host "a" ("a:***:path").
    """

    def repl(m: re.Match) -> str:
        scheme, userinfo = m["scheme"], m["userinfo"]
        if scheme.lower().startswith("http"):
            return f"{scheme}***@"
        if ":" in userinfo:
            return f"{scheme}{userinfo.split(':', 1)[0]}:***@"
        return m.group(0)

    text = _URL_USERINFO.sub(repl, text)
    return _SCP_PASSWORD.sub(lambda m: f"{m['user']}:***:", text)


def set_https_allowed(allowed: bool) -> None:
    """Set by the window from settings.json at start and when the user changes it."""
    global _https_allowed
    _https_allowed = bool(allowed)


def https_allowed() -> bool:
    return _https_allowed


def allowed_transports(extra: tuple[str, ...] | None = None) -> tuple[str, ...]:
    """The transports git may use besides local folders."""
    extra = extra_protocols() if extra is None else extra
    return (*ALWAYS_ALLOWED, *(("https",) if _https_allowed else ()), *extra)

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_HELPER = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)::")
# scp-style "[user@]host:path": a ':' before any '/' (git's own rule).
_SCP = re.compile(r"^[^/:]+:")

# git's aliases for ssh.
_SSH_ALIASES = {"ssh", "git+ssh", "ssh+git"}

CREDENTIALS_ADVICE = (
    "Git stores a remote URL as it is, in clear text, in .git/config, so the password "
    "or token would travel with every copy or backup of the repository. Use an SSH key "
    "instead, or for https a credential helper (GNOME Keyring via "
    "git-credential-libsecret, osxkeychain on macOS)."
)


def extra_protocols() -> tuple[str, ...]:
    """Transports enabled in the configuration (`security.extra_protocols`)."""
    return tuple(config.current()["security.extra_protocols"])


def protocol_options(extra: tuple[str, ...] | None = None) -> list[str]:
    """The `-c` options of every git call: everything not listed is refused by git
    itself (git://, http://, ext::, fd::, unknown helpers), also for URLs from an
    existing .git/config, an insteadOf rewrite or a submodule."""
    options = ["-c", "protocol.allow=never", "-c", "protocol.file.allow=user"]
    for name in allowed_transports(extra):
        options += ["-c", f"protocol.{name}.allow=always"]
    return options


def url_protocol(url: str) -> str:
    """The transport git uses for `url`, with git's names: "https", "ssh", "file",
    "git", "http", or a helper name ("ext" for ext::...)."""
    url = url.strip()
    helper = _HELPER.match(url)
    if helper:
        return helper.group(1).lower()
    scheme = _SCHEME.match(url)
    if scheme:
        name = scheme.group(1).lower()
        if name in _SSH_ALIASES:
            return "ssh"
        return name
    if _SCP.match(url):
        return "ssh"
    return "file"


# Not a transport: the name blocked_protocol gives a misleading scp-style URL.
AMBIGUOUS = "ambiguous host"


def ambiguous_host(url: str | None) -> str | None:
    """For an scp-style URL with an '@' after its first ':' ("evil.com:x@github.com:
    me/app.git"), the host git really connects to ("evil.com": everything before the
    first ':'), which is not the host the text suggests. None for any other URL.
    Milestone 24 audit, C1: such a URL is never contacted and never shown with the
    misleading part (runner.redact)."""
    url = (url or "").strip()
    if not url or _SCHEME.match(url) or _HELPER.match(url) or url.startswith(("/", "~")) \
            or not _SCP.match(url):
        return None
    colon = url.find(":")
    first_segment = url[colon + 1:].split("/", 1)[0]
    if "@" not in first_segment:
        return None
    return url[:colon].rpartition("@")[2]


def blocked_protocol(url: str | None, extra: tuple[str, ...] | None = None) -> str | None:
    """The protocol name if git would refuse `url` (see protocol_options), else None.
    A misleading scp-style URL (ambiguous_host) is refused too, as AMBIGUOUS."""
    if not url:
        return None
    if ambiguous_host(url) is not None:
        return AMBIGUOUS
    protocol = url_protocol(url)
    if protocol == "file" or protocol in allowed_transports(extra):
        return None
    return protocol


def blocked_message(protocol: str) -> str:
    """Plain words for a remote whose transport is not allowed."""
    if protocol == AMBIGUOUS:
        return ("This remote URL is misleading: in a URL like a:b@c:path Git connects to the "
                "computer before the first ':' (a), not to c. gitcc does not contact it. Check "
                "where it should point, then remove the remote and add it again with a plain "
                "URL such as git@c:path.")
    if protocol == "https":
        return ("Protocol not allowed: https. gitcc connects with SSH keys and to local folders "
                "only, so no certificate authority, proxy or password is involved. Use the "
                "remote's SSH URL (e.g. git@github.com:owner/repo.git), or turn https on with "
                "\"https\" in the console bar.")
    if protocol == "git":
        return ("Protocol not allowed: git://. It is unauthenticated and unencrypted: use SSH "
                "or https, or (only on a trusted LAN) add \"git\" to security.extra_protocols "
                "in the configuration file.")
    if protocol == "http":
        return ("Protocol not allowed: http://. Plain http is unencrypted, so anyone on the "
                "network could read or change what is sent: use https:// or SSH.")
    return (f"Protocol not allowed: {protocol}. gitcc only uses SSH, local folders and "
            "(if turned on) https.")


def _authority_userinfo(url: str) -> tuple[str | None, str | None]:
    """(scheme, user-info) of `url`; user-info is None when there is none."""
    scheme = _SCHEME.match(url)
    if scheme:
        rest = url[scheme.end():]
        authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
        userinfo, at, _host = authority.rpartition("@")
        return scheme.group(1).lower(), (userinfo if at else None)
    if url.startswith(("/", "~")) or not _SCP.match(url):
        return None, None  # local path
    host_part = url.split(":", 1)[0]
    # "user:pw@host:path": git reads up to the first ':' as the host, but whoever
    # typed it meant a password; the check below treats it as one.
    at = url.find("@")
    if at != -1 and url.find(":") < at and "/" not in url[:at]:
        return "scp", url[:at]
    userinfo, at_sign, _host = host_part.rpartition("@")
    return "scp", (userinfo if at_sign else None)


def credentials_problem(url: str) -> str | None:
    """Why `url` must not be stored because of credentials, or None.

    Refused: a password part (`user:secret@`) with any scheme; for https any
    user-info at all (tokens are often passed as the user name). A plain user name
    for SSH (ssh://git@host/..., git@host:path) is normal and allowed.
    """
    scheme, userinfo = _authority_userinfo(url.strip())
    if userinfo is None:
        return None
    if ":" in userinfo:
        return "This URL contains a password. " + CREDENTIALS_ADVICE
    if scheme in ("https", "http"):
        return "This https URL contains a user name or token. " + CREDENTIALS_ADVICE
    return None


def has_credentials(url: str | None) -> bool:
    """For URLs already configured: the identity/remote box shows a warning."""
    return bool(url) and credentials_problem(url) is not None
