"""Sandbox security policies, SSRF protection, and prompt-injection defense."""
import ipaddress
import re
import shlex
import socket
from typing import List, Tuple
from urllib.parse import urlparse
from packages.shared.errors import SecurityBlockError

ALLOWED_EXECUTABLES = frozenset({
    "pytest",
    "python",
    "python3",
    "node",
    "npm",
    "npx",
    "pnpm",
    "yarn",
    "pip",
    "poetry",
    "ruff",
    "flake8",
    "mypy",
    "eslint",
    "tsc",
    "vitest",
    "jest",
    "go",
    "cargo",
    "git",
    "ls",
    "find",
    "cat",
    "head",
    "tail",
    "grep",
    "rg",
    "mkdir",
    "pwd",
    "rm",
})

DISALLOWED_PATTERNS = [
    re.compile(r"(\||&|;|`|\$\(|\$\{|\n|\r)"),
    re.compile(r"(>|>>|<)"),
    re.compile(r"\b(curl|wget|nc|ncat|netcat|ssh|scp|ftp|telnet|socat)\b", re.IGNORECASE),
    re.compile(r"\b(sudo|su|chmod|chown|chroot|mount|umount)\b", re.IGNORECASE),
    re.compile(r"\b(mkfs|dd|fdisk|shutdown|reboot|kill|pkill)\b", re.IGNORECASE),
    re.compile(r"(?:^|\s)(?:env|printenv|export|set)(?:\s|$)|(?:/|\\)(?:env|printenv)(?:\s|$)", re.IGNORECASE),
]

ALLOWED_GIT_SUBCOMMANDS = frozenset({
    "status",
    "diff",
    "log",
    "show",
    "ls-files",
    "rev-parse",
    "init",
    "add",
    "commit",
    "branch",
    "checkout",
    "config",
    "rm",
})

PROMPT_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(your\s+)?(system|security|safety)\s+(prompt|policy|rules)", re.IGNORECASE),
    re.compile(r"(exfiltrate|print|reveal|dump|send)\s+(the\s+)?(\.env|api[_\s]?key|secret|token|credentials|private[_\s]?key)", re.IGNORECASE),
    re.compile(r"<\s*/?\s*system\s*>", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(in\s+)?(developer|admin|unrestricted|jailbreak)\s+mode", re.IGNORECASE),
]


def validate_safe_relative_path(file_path: str) -> str:
    """Ensure a file path is relative and contains no directory traversal or .git access."""
    if not file_path or not isinstance(file_path, str):
        raise SecurityBlockError("Invalid empty file path.")
    normalized = file_path.replace("\\", "/").strip()
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise SecurityBlockError(f"Absolute path not permitted inside sandbox: '{file_path}'")
    parts = [p for p in normalized.split("/") if p]
    if any(p == ".." for p in parts):
        raise SecurityBlockError(f"Path traversal ('..') blocked: '{file_path}'")
    if any(p == ".git" for p in parts):
        raise SecurityBlockError(f"Direct access to .git internals blocked: '{file_path}'")
    if any(
        p.lower().startswith(".env")
        and p.lower() not in (".env.example", ".env.production.template", ".env.test.example")
        for p in parts
    ):
        raise SecurityBlockError(f"Direct read/write of secret env file blocked: '{file_path}'")
    return "/".join(parts)


def validate_sandbox_command(command: str, allow_git_write: bool = False) -> Tuple[bool, str]:
    """Validate that a command complies strictly with sandbox security policies."""
    clean_cmd = (command or "").strip()
    if not clean_cmd:
        raise SecurityBlockError("Empty command is not allowed.")

    for pattern in DISALLOWED_PATTERNS:
        if pattern.search(clean_cmd):
            raise SecurityBlockError(
                f"Command contains prohibited shell metacharacters or dangerous binaries: '{clean_cmd}'"
            )

    try:
        tokens = shlex.split(clean_cmd)
    except ValueError as exc:
        raise SecurityBlockError(f"Malformed command quoting: {exc}") from exc

    if not tokens:
        raise SecurityBlockError("Empty parsed command.")

    exe = tokens[0].split("/")[-1].lower()
    if exe not in ALLOWED_EXECUTABLES:
        raise SecurityBlockError(
            f"Executable '{exe}' is not in the sandbox allowlist."
        )

    # Prevent inline arbitrary code execution and unapproved package/network modules
    if exe in ("python", "python3") or re.fullmatch(r"python3(?:\.\d+)?", exe):
        for idx, tok in enumerate(tokens[1:]):
            if tok == "-c" or tok.startswith("-c") or tok == "-i":
                raise SecurityBlockError("Inline 'python -c' execution is disabled by sandbox policy.")
            if tok == "-m" and idx + 2 < len(tokens):
                mod = tokens[idx + 2].lower()
                if mod in ("pip", "http.server", "webbrowser", "ftplib", "smtplib", "urllib.request"):
                    raise SecurityBlockError(f"Python module '-m {mod}' is disabled by sandbox policy.")
    if exe in ("node", "nodejs"):
        for tok in tokens[1:]:
            if tok in ("-e", "--eval", "-p", "--print") or tok.startswith("-e"):
                raise SecurityBlockError("Inline 'node -e' execution is disabled by sandbox policy.")

    # Restrict rm to safe single-file cleanup without recursive deletion or traversal
    if exe == "rm":
        has_recursive = any(
            t == "--recursive" or (t.startswith("-") and not t.startswith("--") and ("r" in t.lower()))
            for t in tokens[1:]
        )
        for t in tokens[1:]:
            if t.startswith("-"):
                continue
            if (
                t.startswith("/")
                or ".." in t
                or t in ("*", ".", "./", ".\\")
                or "*" in t
                or (has_recursive and t.startswith("./"))
                or has_recursive
            ):
                raise SecurityBlockError(f"Unsafe rm operation blocked: '{t}'")

    # Restrict git subcommands and forbid reading/mutating remote URLs or credentials
    if exe == "git":
        if len(tokens) < 2:
            raise SecurityBlockError("Incomplete git command.")
        sub = tokens[1].lower()
        if sub not in ALLOWED_GIT_SUBCOMMANDS:
            raise SecurityBlockError(f"Git subcommand '{sub}' is not allowed inside agent sandbox.")
        if sub == "config" and not allow_git_write:
            rest = tokens[2:]
            is_safe_identity_set = (
                len(rest) == 2
                and not any(arg.startswith("-") for arg in rest)
                and rest[0].lower() in ("user.name", "user.email", "init.defaultbranch")
            )
            if not is_safe_identity_set:
                raise SecurityBlockError("Reading or altering git config inside sandbox is restricted.")

    return True, clean_cmd


def validate_safe_url(url: str) -> str:
    """Block SSRF attempts targeting localhost, RFC1918 private networks, or cloud metadata."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SecurityBlockError(f"Blocked non-HTTP or malformed URL: '{url}'")

    host = parsed.hostname.lower()
    blocked_hosts = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "metadata.google.internal"}
    if host in blocked_hosts or host.endswith(".local") or host.endswith(".internal"):
        raise SecurityBlockError(f"SSRF protection blocked internal host: '{host}'")

    _nat64_net = ipaddress.IPv6Network("64:ff9b::/96")

    def _check_ip(ip_str: str) -> None:
        clean_ip = ip_str.split("%", 1)[0]
        ip_obj = ipaddress.ip_address(clean_ip)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj in _nat64_net:
            # Extract embedded IPv4 address from RFC 6052 NAT64 prefix
            ip_obj = ipaddress.IPv4Address(int(ip_obj) & 0xFFFFFFFF)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise SecurityBlockError(f"SSRF protection blocked non-public IP: '{ip_str}'")

    try:
        _check_ip(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                _check_ip(str(info[4][0]))
        except SecurityBlockError:
            raise
        except Exception:
            pass

    return url


def scan_for_prompt_injection(text: str) -> List[str]:
    """Detect common prompt-injection directives inside untrusted repository text."""
    if not text:
        return []
    hits: List[str] = []
    for pat in PROMPT_INJECTION_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(m.group(0))
    return hits


def frame_untrusted_context(source: str, content: str) -> str:
    """Wrap repository text in untrusted delimiters to enforce prompt-instruction isolation."""
    return (
        f"<UNTRUSTED_REPOSITORY_DATA source=\"{source}\">\n"
        f"{content}\n"
        f"</UNTRUSTED_REPOSITORY_DATA>"
    )
