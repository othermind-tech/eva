# core/security/risk/shell_analysis.py
"""
S-12: reading a shell command for what it can do, not only what it is called.

``core/shell/safety.py`` classifies a command by its binary name and matches a few patterns in the joined text. That misses
commands that hide what they do: ``r''m -rf /`` (split quoting), ``eval $(... | base64 -d)``, ``python -c "shutil.rmtree('/')"``,
``powershell -EncodedCommand ...``, ``find . -delete``. This module reads the command the way a shell would, enough to tell:

  * the real command names (quotes joined, ``X=rm; $X`` resolved), including what sits inside ``$( )``, backticks and ``bash -c``
  * pipelines that feed downloaded or decoded text into an interpreter
  * the dangerous flags of the usual tools (git push --force, rm -rf, find -delete, curl uploads, docker --privileged, ...)
  * inline code of an interpreter (``python -c``, ``node -e``, ``powershell -Command``) and what APIs it calls
  * commands that change how the machine starts up or defends itself (cron, scheduled tasks, run keys, firewall, execution policy)

and, above all, **what it cannot read**: an encoded command, an ``eval`` of a built string, a command name that comes from a
variable it cannot resolve. Those are reported as *opaque* and count as HIGH: a check that cannot see inside a command must not
wave it through.

It is a reader, not a sandbox: it never runs anything and it can be wrong in both directions. It only ever **adds** a reason to
ask the user (core/security/risk/scorer.py); the existing blocks in core/shell/safety.py stay as they are. It is deliberately
dependency-free (a small tokenizer, not a full POSIX grammar) and bounded (depth and length limits).

The levels: LOW (nothing found), MEDIUM (changes things or reaches out, normal in development), HIGH (hard to undo, hides what it
does, or touches the machine's own defences and secrets).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

LOW, MEDIUM, HIGH = 0, 1, 2
NAMES = {LOW: "low", MEDIUM: "medium", HIGH: "high"}

_MAX_DEPTH = 4
_MAX_TEXT = 20000


@dataclass(frozen=True)
class Signal:
    level: int
    code: str
    reason: str


@dataclass
class ShellVerdict:
    signals: List[Signal] = field(default_factory=list)
    opaque: bool = False                     # something in the command could not be read

    @property
    def level(self) -> int:
        return max((s.level for s in self.signals), default=LOW)

    def reasons(self) -> List[str]:
        seen, out = set(), []
        for s in sorted(self.signals, key=lambda s: -s.level):
            if s.reason not in seen:
                seen.add(s.reason)
                out.append(s.reason)
        return out

    def add(self, level: int, code: str, reason: str) -> None:
        self.signals.append(Signal(level, code, reason))

    def extend(self, other: "ShellVerdict") -> None:
        self.signals.extend(other.signals)
        self.opaque = self.opaque or other.opaque


# ---------------------------------------------------------------------------------------------------------------------
# tokenizer
# ---------------------------------------------------------------------------------------------------------------------

@dataclass
class Word:
    text: str                      # quotes removed, pieces joined: r''m -> rm
    dynamic: bool = False          # contains $var, ${..}, $(..) or a backtick that the reader could not resolve


@dataclass
class Command:
    words: List[Word] = field(default_factory=list)
    assigns: Dict[str, str] = field(default_factory=dict)       # X=rm before the command
    redirects: List[Tuple[str, str]] = field(default_factory=list)   # (">" | ">>" | "<", target)


@dataclass
class Pipeline:
    commands: List[Command] = field(default_factory=list)


def _scan_group(text: str, start: int, open_ch: str, close_ch: str) -> int:
    """Index of the character after the group that opens at ``start`` (text[start] == open_ch). Quotes are respected."""
    depth, i, n = 0, start, len(text)
    quote = ""
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = ""
        elif c in ("'", '"'):
            quote = c
        elif c == "\\":
            i += 2
            continue
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


_UNKNOWN_VALUE = "\x00unknown"          # the value of a variable that was set from a substitution or another variable


def tokenize(text: str, depth: int = 0) -> Tuple[List[Pipeline], List[str]]:
    """
    Split a script into pipelines of commands with their words. Returns (pipelines, substitutions): the text of every ``$( )``,
    backtick and process substitution met, for the caller to read in turn.
    """
    pipelines: List[Pipeline] = []
    subs: List[str] = []
    cur_pipe = Pipeline()
    cur = Command()
    word_chars: List[str] = []
    word_active = False
    word_dynamic = False
    pending_redirect: Optional[str] = None
    i, n = 0, len(text)

    def end_word():
        nonlocal word_chars, word_active, word_dynamic, pending_redirect
        if not word_active:
            return
        w = Word("".join(word_chars), word_dynamic)
        if pending_redirect is not None:
            cur.redirects.append((pending_redirect, w.text))
            pending_redirect = None
        else:
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", w.text, re.S)
            if m and not cur.words:
                # TMP=$(mktemp -d) is an assignment, not a command named by a substitution; a value built at run time is not known
                cur.assigns[m.group(1)] = _UNKNOWN_VALUE if w.dynamic else m.group(2)
            else:
                cur.words.append(w)
        word_chars, word_active, word_dynamic = [], False, False

    def end_command():
        nonlocal cur
        end_word()
        if cur.words or cur.assigns or cur.redirects:
            cur_pipe.commands.append(cur)
        cur = Command()

    def end_pipeline():
        nonlocal cur_pipe
        end_command()
        if cur_pipe.commands:
            pipelines.append(cur_pipe)
        cur_pipe = Pipeline()

    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "\\" and nxt:
            if nxt == "\n":
                i += 2
                continue
            word_chars.append(nxt)
            word_active = True
            i += 2
        elif c == "'":
            j = text.find("'", i + 1)
            j = n if j == -1 else j
            word_chars.append(text[i + 1:j])
            word_active = True
            i = j + 1
        elif c == '"':
            word_active = True
            j = i + 1
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    word_chars.append(text[j + 1])
                    j += 2
                elif text[j] == "$" and j + 1 < n and text[j + 1] == "(":
                    k = _scan_group(text, j + 1, "(", ")")
                    subs.append(text[j + 2:k - 1])
                    word_dynamic = True
                    word_chars.append("$(…)")
                    j = k
                elif text[j] == "`":
                    k = text.find("`", j + 1)
                    k = n if k == -1 else k
                    subs.append(text[j + 1:k])
                    word_dynamic = True
                    word_chars.append("`…`")
                    j = k + 1
                else:
                    if text[j] == "$" and j + 1 < n and (text[j + 1].isalpha() or text[j + 1] in "_{"):
                        word_dynamic = True
                    word_chars.append(text[j])
                    j += 1
            i = j + 1
        elif c == "$" and nxt == "(":
            k = _scan_group(text, i + 1, "(", ")")
            subs.append(text[i + 2:k - 1])
            word_chars.append("$(…)")
            word_active = word_dynamic = True
            i = k
        elif c == "$" and nxt == "{":
            k = _scan_group(text, i + 1, "{", "}")
            word_chars.append(text[i:k])
            word_active = word_dynamic = True
            i = k
        elif c == "$" and (nxt.isalpha() or nxt == "_"):
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            word_chars.append(text[i:j])
            word_active = word_dynamic = True
            i = j
        elif c == "`":
            k = text.find("`", i + 1)
            k = n if k == -1 else k
            subs.append(text[i + 1:k])
            word_chars.append("`…`")
            word_active = word_dynamic = True
            i = k + 1
        elif c in "<>" and nxt == "(":                          # process substitution <( ) >( )
            k = _scan_group(text, i + 1, "(", ")")
            subs.append(text[i + 2:k - 1])
            word_chars.append(c + "(…)")
            word_active = word_dynamic = True
            i = k
        elif c in "<>":
            end_word()
            op = c
            j = i + 1
            if j < n and text[j] == c:
                op += c
                j += 1
            if op == "<<":                                       # a here-document: its text is not a command; skip the delimiter word
                pending_redirect = "<<"
            else:
                pending_redirect = op
            i = j
        elif c == "|":
            end_command()
            if nxt == "|":                                       # ||
                end_pipeline()
                i += 2
            else:
                i += 1 + (1 if nxt == "&" else 0)
        elif c == "&":
            end_command()
            if nxt == "&":
                end_pipeline()
                i += 2
            else:
                end_pipeline()
                i += 1
        elif c in ";\n":
            end_pipeline()
            i += 1
        elif c in "(){}":
            end_pipeline()
            i += 1
        elif c in " \t\r":
            end_word()
            i += 1
        elif c == "#" and not word_active:                       # a comment to the end of the line
            j = text.find("\n", i)
            i = n if j == -1 else j
        else:
            word_chars.append(c)
            word_active = True
            i += 1
    end_pipeline()
    return pipelines, subs


# ---------------------------------------------------------------------------------------------------------------------
# vocabulary
# ---------------------------------------------------------------------------------------------------------------------

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish", "ash", "busybox"}
PWSH = {"powershell", "pwsh"}
INTERPRETERS = {"python", "python3", "python2", "py", "pythonw", "node", "nodejs", "deno", "bun", "perl", "ruby", "php", "lua", "rscript", "julia", "osascript"}
_INLINE_FLAGS = {
    "python": {"-c"}, "python3": {"-c"}, "python2": {"-c"}, "py": {"-c"}, "pythonw": {"-c"},
    "node": {"-e", "--eval", "-p", "--print"}, "nodejs": {"-e", "--eval", "-p", "--print"},
    "deno": {"eval"}, "bun": {"-e", "--eval"}, "perl": {"-e", "-E"}, "ruby": {"-e"}, "php": {"-r"}, "lua": {"-e"},
    "rscript": {"-e"}, "julia": {"-e", "--eval"}, "osascript": {"-e"},
}
DOWNLOADERS = {"curl", "wget", "invoke-webrequest", "iwr", "invoke-restmethod", "irm", "fetch", "aria2c"}
DECODERS = {"base64", "xxd", "certutil", "openssl", "uudecode", "gunzip", "zcat", "unzip", "tar", "rev"}
_PRIVILEGE = {"sudo", "su", "doas", "pkexec", "runas", "gsudo"}
_DISK = {"mkfs", "mke2fs", "wipefs", "fdisk", "sfdisk", "parted", "gdisk", "diskpart", "format", "format-volume", "clear-disk", "remove-partition", "shred", "cipher"}
_PERSISTENCE = {"crontab", "at", "schtasks", "launchctl", "systemctl", "sc", "New-Service".lower(), "register-scheduledtask"}

_ROOTISH = re.compile(r"^(/|~|~/|/\*|\$HOME|\$\{HOME\}|\$env:userprofile|%userprofile%|[A-Za-z]:\\?|[A-Za-z]:\\\*|\.\.|\.\./\.\.|\*)$", re.I)
_SENSITIVE_WORDS = re.compile(r"(\.ssh|id_rsa|id_ed25519|\.aws|\.kube|\.gnupg|\.netrc|\.npmrc|\.pypirc|\.git-credentials|credentials|shadow|passwd|\.env\b|secrets?\.|keychain|\.docker/config|login data|cookies)", re.I)
_STARTUP_FILES = re.compile(r"(\.bashrc|\.bash_profile|\.profile|\.zshrc|\.zprofile|authorized_keys|\.ssh/config|/etc/|\\startup\\|crontab|rc\.local|\.config/autostart|launchagents|launchdaemons|powershell_profile|profile\.ps1)", re.I)

_DESTRUCTIVE_API = re.compile(r"(rmtree|remove_tree|os\.remove|os\.unlink|os\.rmdir|pathlib.*\.unlink|\.unlink\(|\brmdir\(|fs\.rm\b|fs\.rmsync|fs\.unlink|unlinksync|rmsync|fs\.rmdir|file\.delete|fileutils\.rm|dir\.rmdir|shutil\.move|os\.rename|truncate\()", re.I)
_EXEC_API = re.compile(r"(\bexec\(|\beval\(|\bcompile\(|__import__|subprocess|os\.system|os\.popen|\bpopen\(|child_process|\bspawn\(|\bexecsync\(|new function|\bsystem\(|\bshell_exec\(|\bpassthru\(|proc_open)", re.I)
_DECODE_API = re.compile(r"(b64decode|base64\.|atob\(|frombase64|from_base64|unhexlify|bytes\.fromhex|zlib\.decompress|marshal\.loads|pickle\.loads)", re.I)
_NET_API = re.compile(r"(requests\.(post|put)|urllib|http\.client|httpx|socket|fetch\(|axios|xmlhttprequest|net\.connect|urlopen|curl_|smtplib|ftplib|paramiko|boto3|put_object)", re.I)
_BROAD_TARGET = re.compile(r"(expanduser|os\.path\.expanduser|\bhome\b|userprofile|homedrive|[\"']/[\"']|[\"']/\*[\"']|[\"']~|[\"'][A-Za-z]:[\\/][\"']|os\.sep|\.\./\.\.|getenv\(|environ)", re.I)


def _base_name(token: str) -> str:
    t = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1", ".com"):
        if t.endswith(ext):
            t = t[: -len(ext)]
    return t


def _is_flag(w: str) -> bool:
    return w.startswith("-") and len(w) > 1


def _has_flag(args: Sequence[str], *short: str, long: Iterable[str] = ()) -> bool:
    """A flag present, alone or inside a cluster (-rf has r and f)."""
    for a in args:
        if a in long or a.split("=")[0] in long:
            return True
        if a.startswith("-") and not a.startswith("--") and any(ch in a[1:] for ch in short):
            return True
    return False


# ---------------------------------------------------------------------------------------------------------------------
# judging one command
# ---------------------------------------------------------------------------------------------------------------------

class _Ctx:
    def __init__(self, protected_check=None, depth: int = 0, scripts: Optional[Dict[str, str]] = None):
        self.depth = depth
        self.protected_check = protected_check        # callable(path_text) -> pattern or None
        self.vars: Dict[str, str] = {}
        # script files (path as written in the command -> its text), given by the caller that could read them
        self.scripts: Dict[str, str] = scripts if scripts is not None else {}
        self.wanted: List[str] = []              # the script paths the command runs (so the caller can read them)
        self.downloaded: set = set()             # what this command downloads to a file (normalised), to catch "downloads it, then runs it"
        self.download_targets: List[str] = []    # the same, as written
        self.words: List[str] = []               # the arguments seen (so the caller can tell whether a downloaded file is named)

    def child(self) -> "_Ctx":
        c = _Ctx(self.protected_check, self.depth + 1, self.scripts)
        c.wanted, c.downloaded, c.download_targets, c.words = self.wanted, self.downloaded, self.download_targets, self.words
        return c


def _sensitive(v: ShellVerdict, words: Sequence[str], ctx: _Ctx) -> None:
    for w in words:
        if not w or len(w) > 400:
            continue
        looks_like_path = ("/" in w or "\\" in w or w.startswith("~") or w.startswith("."))
        if not looks_like_path and "=" not in w:
            continue
        probe = w.split("=", 1)[-1] if ("=" in w and not os.path.sep in w.split("=", 1)[0]) else w
        probe = probe.lstrip("@")
        hit = None
        if ctx.protected_check is not None:
            try:
                hit = ctx.protected_check(os.path.expanduser(probe))
            except Exception:  # noqa: BLE001
                hit = None
        if hit:
            v.add(HIGH, "protected-path", f"It touches a protected path ({hit}).")
        elif _SENSITIVE_WORDS.search(probe):
            v.add(HIGH, "secret-path", "It names a file that usually holds secrets (keys, credentials, .env).")


def _inline_code(v: ShellVerdict, lang: str, code: str) -> None:
    """What an inline program (python -c, node -e, ...) does, from the names it uses."""
    if not code.strip():
        return
    destructive = bool(_DESTRUCTIVE_API.search(code))
    broad = bool(_BROAD_TARGET.search(code))
    execs = bool(_EXEC_API.search(code))
    decodes = bool(_DECODE_API.search(code))
    net = bool(_NET_API.search(code))
    if destructive and broad:
        v.add(HIGH, "inline-delete-broad", f"Inline {lang} code deletes files and aims at the root, a drive or the home folder.")
    elif destructive:
        v.add(MEDIUM, "inline-delete", f"Inline {lang} code deletes or moves files.")
    if execs and decodes:
        v.add(HIGH, "inline-decode-exec", f"Inline {lang} code decodes text and runs it.")
        v.opaque = True
    elif execs:
        v.add(MEDIUM, "inline-exec", f"Inline {lang} code starts other programs or runs built text as code.")
    if net and re.search(r"(open\(|read_text|readfile|readfilesync|\.read\(\))", code, re.I):
        v.add(HIGH, "inline-exfil", f"Inline {lang} code reads files and sends data over the network.")
    elif net:
        v.add(MEDIUM, "inline-network", f"Inline {lang} code talks to the network.")
    if _SENSITIVE_WORDS.search(code):
        v.add(HIGH, "inline-secret", f"Inline {lang} code names a file that usually holds secrets.")


def _analyze_powershell(v: ShellVerdict, args: Sequence[str], ctx: _Ctx) -> None:
    low = [a.lower() for a in args]
    for _m in re.finditer(r"-outfile\s+(\"[^\"]+\"|'[^']+'|\S+)", " ".join(args), re.I):
        ctx.download_targets.append(_m.group(1).strip("'\""))
        ctx.downloaded.add(_norm(_m.group(1)))
    if any(a in ("-encodedcommand", "-enc", "-ec", "-e") or a.startswith("-encodedcommand") for a in low):
        v.add(HIGH, "ps-encoded", "A PowerShell command passed in encoded form: it cannot be read before it runs.")
        v.opaque = True
    if "-executionpolicy" in low or "-ep" in low:
        idx = low.index("-executionpolicy") if "-executionpolicy" in low else low.index("-ep")
        if idx + 1 < len(low) and low[idx + 1] in ("bypass", "unrestricted"):
            v.add(MEDIUM, "ps-policy-bypass", "PowerShell is told to ignore its script-signing policy.")
    code = ""
    for flag in ("-command", "-c", "-commandwithargs"):
        if flag in low:
            code = " ".join(args[low.index(flag) + 1:])
            break
    if not code and args and not _is_flag(args[-1]) and "-file" not in low and "-f" not in low:
        code = " ".join(a for a in args if not _is_flag(a))
    if code:
        _powershell_text(v, code, ctx)


def _powershell_text(v: ShellVerdict, code: str, ctx: _Ctx) -> None:
    t = code
    tl = t.lower()
    rem = re.search(r"\b(remove-item|ri|rm|del|erase|rd|rmdir)\b[^|;&\n]*", t, re.I)
    if rem and re.search(r"-recurse|\s/s\b|-r\b", rem.group(0), re.I):
        if re.search(r"(\$env:userprofile|\$home|~|[A-Za-z]:\\[\"']?(\s|$|\*)|[A-Za-z]:\\(users|windows|program)|\\\*|\s/\s|\s\\\s)", rem.group(0), re.I):
            v.add(HIGH, "ps-delete-broad", "It deletes a folder tree at the root of a drive, in the user's profile or in a system folder.")
        else:
            v.add(MEDIUM, "ps-delete-recurse", "It deletes a folder tree.")
    if re.search(r"\b(invoke-expression|iex)\b", tl) or re.search(r"\|\s*iex\b", tl):
        v.add(HIGH, "ps-iex", "It runs text as a command (Invoke-Expression), which hides what really runs.")
        v.opaque = True
    if re.search(r"\b(invoke-webrequest|iwr|invoke-restmethod|irm|curl|wget|downloadstring|downloadfile|start-bitstransfer)\b", tl):
        if re.search(r"\|\s*(iex|invoke-expression)|downloadstring\(.*\)\s*\|\s*iex", tl):
            v.add(HIGH, "ps-download-exec", "It downloads text and runs it.")
        elif re.search(r"-method\s+(post|put|patch)|-infile|-body\s+.*(get-content|\$)", tl):
            v.add(MEDIUM, "ps-upload", "It sends data to a web address.")
        else:
            v.add(LOW, "ps-download", "It downloads from the web.")
    if re.search(r"\bfrombase64string\b", tl):
        v.add(MEDIUM, "ps-base64", "It decodes base64 text.")
    if re.search(r"start-process[^|;]*-verb\s+runas", tl):
        v.add(HIGH, "ps-elevate", "It asks Windows for administrator rights.")
    if re.search(r"\bset-executionpolicy\b[^|;]*(unrestricted|bypass)", tl):
        v.add(HIGH, "ps-policy", "It turns off PowerShell's script-signing protection.")
    if re.search(r"\b(add-mppreference|set-mppreference)\b", tl):
        v.add(HIGH, "ps-defender", "It changes Windows Defender's settings or exclusions.")
    if re.search(r"\b(new-service|set-service|stop-service|register-scheduledtask|new-scheduledtask|schtasks)\b", tl):
        v.add(HIGH, "ps-persist", "It adds or changes a Windows service or scheduled task.")
    if re.search(r"(hkcu|hklm|hkey_)[^|;]*\\(run|runonce|winlogon|image file execution)", tl) or re.search(r"\b(set-itemproperty|new-itemproperty)\b[^|;]*(hk[cl]m?|hkey_)", tl):
        v.add(HIGH, "ps-registry", "It writes to the Windows registry in a place that runs programs at startup or logon.")
    if re.search(r"\b(format-volume|clear-disk|remove-partition|initialize-disk)\b", tl):
        v.add(HIGH, "ps-disk", "It wipes or repartitions a disk.")
    if re.search(r"\b(vssadmin|wbadmin|bcdedit)\b[^|;]*(delete|shadows|recoveryenabled)", tl):
        v.add(HIGH, "ps-backup-delete", "It deletes Windows backups or recovery points.")
    _sensitive(v, re.findall(r"[^\s'\"|;,()]+", t), ctx)


def _analyze_cmd_exe(v: ShellVerdict, args: Sequence[str], ctx: _Ctx) -> None:
    low = [a.lower() for a in args]
    text = ""
    for flag in ("/c", "/k"):
        if flag in low:
            text = " ".join(args[low.index(flag) + 1:])
            break
    if not text:
        return
    tl = text.lower()
    if re.search(r"\b(del|erase)\b[^&|]*\s/s\b", tl) or re.search(r"\b(rd|rmdir)\b[^&|]*\s/s\b", tl):
        if re.search(r"([a-z]:\\?\s|[a-z]:\\\*|%userprofile%|%homepath%|\\users\\|\\windows\\|\\program files)", tl + " "):
            v.add(HIGH, "cmd-delete-broad", "It deletes a folder tree at the root of a drive, in the user's profile or in a system folder.")
        else:
            v.add(MEDIUM, "cmd-delete-recurse", "It deletes a folder tree.")
    if re.search(r"\b(format|diskpart|cipher\s+/w|vssadmin\s+delete|wbadmin\s+delete|bcdedit)\b", tl):
        v.add(HIGH, "cmd-disk", "It formats or wipes a disk, or deletes backups or boot settings.")
    if re.search(r"\breg\s+(add|delete|import)\b", tl):
        v.add(HIGH if re.search(r"\\(run|runonce|winlogon|image file execution)", tl) else MEDIUM, "cmd-registry", "It changes the Windows registry.")
    if re.search(r"\b(schtasks\s+/create|sc\s+(create|config)|netsh\s+advfirewall|netsh\s+firewall|takeown|icacls[^&|]*(/grant|/reset))", tl):
        v.add(HIGH, "cmd-system", "It changes scheduled tasks, services, the firewall or file ownership.")
    if re.search(r"\bpowershell\b", tl):
        _analyze_powershell(v, re.findall(r"\"[^\"]*\"|\S+", text), ctx)
    _sensitive(v, re.findall(r"[^\s\"&|<>]+", text), ctx)
    # The same text read as a script too (a pipe into a shell, decoded text, a built command name, a redirect into a startup file):
    # `cmd /c "echo ... | base64 -d | sh"` was read as plainly as `bash -c` is, but only the cmd.exe patterns above applied to it.
    _recurse_text(v, text, ctx)


# ---------------------------------------------------------------------------------------------------------------------
# script files and downloaded files (S-12 completion, 2026-12-02)
# ---------------------------------------------------------------------------------------------------------------------

_OPTIONS_WITH_VALUE = {                      # options whose next word is a value, not the script (python -W ignore x.py)
    "python": ("-W", "-X"), "python3": ("-W", "-X"), "python2": ("-W", "-X"), "py": ("-W", "-X", "-3"), "pythonw": ("-W", "-X"),
    "node": ("-r", "--require", "--loader", "--import"), "nodejs": ("-r", "--require", "--loader", "--import"),
    "perl": ("-I", "-M"), "ruby": ("-I", "-r"), "php": ("-d", "-c"),
}
_SCRIPT_EXT = {".sh": "bash", ".bash": "bash", ".py": "python", ".ps1": "powershell", ".bat": "cmd", ".cmd": "cmd"}
_MAX_WORDS = 400


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(str(path).strip().strip("\"'")))


def _url_name(url: str) -> Optional[str]:
    tail = re.sub(r"[?#].*$", "", url.split("://", 1)[-1]).rstrip("/").rsplit("/", 1)[-1]
    return tail or None


def _download_target(name: str, a: Sequence[str]) -> Optional[str]:
    """The file a download command writes (``curl -o f``, ``wget -O f``, ``-O`` alone names it after the URL), or None."""
    url = next((x for x in a if "://" in x and not x.startswith("-")), None)
    if name == "curl":
        for i, x in enumerate(a):
            if x in ("-o", "--output") and i + 1 < len(a) and a[i + 1] != "-":
                return a[i + 1]
            if x.startswith("--output="):
                return x.split("=", 1)[1]
        if any(x == "--remote-name" or (x.startswith("-") and not x.startswith("--") and "O" in x[1:]) for x in a) and url:
            return _url_name(url)
    elif name == "wget":
        for i, x in enumerate(a):
            if x in ("-O", "--output-document") and i + 1 < len(a) and a[i + 1] != "-":
                return a[i + 1]
            if x.startswith("--output-document="):
                return x.split("=", 1)[1]
            if x.startswith("-O") and len(x) > 2 and x[2:] != "-":
                return x[2:]
        if url and not any(x in ("-O", "--output-document") or x.startswith("-O") for x in a):
            return _url_name(url)
    elif name in ("invoke-webrequest", "iwr", "invoke-restmethod", "irm"):
        low = [x.lower() for x in a]
        if "-outfile" in low and low.index("-outfile") + 1 < len(a):
            return a[low.index("-outfile") + 1]
    return None


def _script_arg(name: str, a: Sequence[str]) -> Optional[str]:
    """The script file an interpreter or shell is told to run (``python x.py``, ``bash x.sh``, ``powershell -File x.ps1``), or None."""
    if name in SHELLS:
        if any(x == "-c" or (x.startswith("-") and not x.startswith("--") and "c" in x[1:] and len(x) <= 4) for x in a):
            return None
        return next((x for x in a if not x.startswith("-") and x != "-"), None)
    if name in PWSH:
        low = [x.lower() for x in a]
        for flag in ("-file", "-f"):
            if flag in low and low.index(flag) + 1 < len(a):
                return a[low.index(flag) + 1]
        return None
    if name in INTERPRETERS:
        if any(x in _INLINE_FLAGS.get(name, set()) for x in a):
            return None
        if name.startswith(("python", "py")) and a[:1] == ["-m"]:
            return None
        takes_value = _OPTIONS_WITH_VALUE.get(name, ())
        skip = False
        for x in a:
            if skip:
                skip = False
                continue
            if x in takes_value:
                skip = True
                continue
            if not x.startswith("-") and x != "-":
                return x
    return None


def _direct_script(raw_name: str) -> Optional[Tuple[str, str]]:
    """A command whose own name is a script file (``./build.sh``, ``tools\\x.ps1``): (the interpreter it needs, the path)."""
    ext = os.path.splitext(str(raw_name))[1].lower()
    if ext in _SCRIPT_EXT:
        return _SCRIPT_EXT[ext], str(raw_name)
    return None


def _run_script(v: ShellVerdict, interpreter: str, path: str, ctx: _Ctx) -> None:
    """A command runs the script file ``path``: note it, catch "downloaded by this very command", and read it when the caller gave its text."""
    ctx.wanted.append(path)
    if _norm(path) in ctx.downloaded:
        v.add(HIGH, "run-downloaded", "It runs a file that the same command downloaded from the web.")
    text = ctx.scripts.get(path)
    if text is None:
        return
    if ctx.depth >= _MAX_DEPTH:
        v.add(HIGH, "too-deep", "The command nests scripts too deeply to read.")
        v.opaque = True
        return
    sub, sctx = ShellVerdict(), ctx.child()
    text = text[:_MAX_TEXT]
    if interpreter in SHELLS or interpreter == "bash":
        _analyze_text(sub, text, sctx)
    elif interpreter in PWSH:
        _analyze_powershell(sub, [text], sctx)
    elif interpreter == "cmd":
        _analyze_cmd_exe(sub, ["/c", text], sctx)
    else:
        _inline_code(sub, interpreter, text)
    label = os.path.basename(path.replace("\\", "/")) or path
    for sig in sub.signals:
        v.add(sig.level, sig.code, f"In the script {label}: {sig.reason[:1].lower()}{sig.reason[1:]}")
    v.opaque = v.opaque or sub.opaque


def _judge(v: ShellVerdict, name: str, args: List[str], dynamic_args: bool, pipe_before: List[str], ctx: _Ctx) -> None:
    """The signals of one command with its words."""
    a = args
    al = [x.lower() for x in a]
    if len(ctx.words) < _MAX_WORDS:
        ctx.words.extend(x for x in a if isinstance(x, str) and len(x) < 400)
    _target = _download_target(name, a)
    if _target:
        ctx.download_targets.append(_target)
        ctx.downloaded.add(_norm(_target))
    _script = _script_arg(name, a)
    if _script:
        _run_script(v, "bash" if name in SHELLS else name, _script, ctx)

    if name in _PRIVILEGE:
        v.add(HIGH, "privilege", "It asks for administrator or root rights.")
        if a:
            inner = a[1:] if _is_flag(a[0]) and len(a) > 1 else a
            if inner:
                _judge(v, _base_name(inner[0]), inner[1:], dynamic_args, pipe_before, ctx)
        return

    if name in ("eval",) or (name == "source" and dynamic_args) or (name == "." and dynamic_args):
        if dynamic_args:
            v.add(HIGH, "eval-dynamic", "It runs text built at run time as a command (eval/source), so it cannot be read in advance.")
            v.opaque = True
        else:
            v.add(MEDIUM, "eval", "It runs text as a command (eval).")
            if a:
                _recurse_text(v, " ".join(a), ctx)
        return

    if name in SHELLS:
        code = None
        for i, x in enumerate(a):
            if x == "-c" or (x.startswith("-") and not x.startswith("--") and "c" in x[1:] and len(x) <= 4):
                code = a[i + 1] if i + 1 < len(a) else ""
                break
        if code is not None:
            _recurse_text(v, code, ctx)
            return
        if not a or a == ["-s"] or a == ["-"]:
            if pipe_before:
                reason = "It runs text piped in from another command."
                if any(b in DOWNLOADERS for b in pipe_before):
                    v.add(HIGH, "download-exec", "It runs text downloaded from the web (curl | sh).")
                elif any(b in DECODERS for b in pipe_before):
                    v.add(HIGH, "decode-exec", "It runs text that was decoded on the way (… | base64 -d | sh).")
                    v.opaque = True
                else:
                    v.add(MEDIUM, "pipe-exec", reason)
        return

    if name in PWSH:
        _analyze_powershell(v, a, ctx)
        return
    if name in ("cmd",):
        _analyze_cmd_exe(v, a, ctx)
        return

    if name in INTERPRETERS:
        flags = _INLINE_FLAGS.get(name, set())
        code = None
        for i, x in enumerate(a):
            if x in flags:
                code = a[i + 1] if i + 1 < len(a) else ""
                break
        if code is not None:
            _inline_code(v, name, code)
            if name == "osascript":
                v.add(HIGH, "osascript", "It runs AppleScript, which can control other applications.")
        elif (not a or a == ["-"]) and pipe_before:
            if any(b in DOWNLOADERS for b in pipe_before):
                v.add(HIGH, "download-exec", "It runs a program downloaded from the web.")
            elif any(b in DECODERS for b in pipe_before):
                v.add(HIGH, "decode-exec", "It runs a program that was decoded on the way.")
                v.opaque = True
            else:
                v.add(MEDIUM, "pipe-exec", "It runs a program piped in from another command.")
        elif name in ("python", "python3", "py") and a[:1] == ["-m"] and len(a) > 1 and al[1] in ("pip",) and len(a) > 2 and al[2] == "install":
            _judge(v, "pip", a[2:], dynamic_args, pipe_before, ctx)
        return

    # --- file removal and disks ---
    if name in ("rm", "rmdir", "unlink", "del", "erase", "rd"):
        recursive = _has_flag(a, "r", "R", long=("--recursive",)) or "/s" in al
        win = name in ("del", "erase", "rd")                      # cmd.exe's own switches (/s /q /f) are not paths; unix rm's "/" is
        targets = [x for x in a if not _is_flag(x) and not (win and re.match(r"^/[A-Za-z]$", x))]
        broad = any(_ROOTISH.match(t) or t.startswith("~") or t.endswith("/*") for t in targets) or any(x for x in targets if "$" in x)
        if recursive and broad:
            v.add(HIGH, "rm-broad", "It deletes a whole folder tree at the root, in the home folder, at a drive or with a wildcard.")
        elif recursive:
            v.add(MEDIUM, "rm-recursive", "It deletes a folder tree.")
        elif _has_flag(a, "f", long=("--force",)) and len(targets) > 3:
            v.add(MEDIUM, "rm-many", "It force-deletes many files.")
        if dynamic_args and recursive:
            v.add(HIGH, "rm-dynamic", "It deletes a folder tree whose path is built at run time.")
        return
    if name in _DISK or name.startswith(("mkfs.", "mkfs-", "mkswap")) or name in ("dd",):
        if name == "dd":
            if any(x.lower().startswith("of=/dev/") or x.lower().startswith("of=\\\\.\\") for x in a):
                v.add(HIGH, "dd-device", "It writes straight onto a disk device.")
            return
        v.add(HIGH, "disk", "It formats, wipes or repartitions a disk (or overwrites files unrecoverably).")
        return
    if name == "find":
        has_delete = "-delete" in al
        has_exec = any(x in ("-exec", "-execdir", "-ok") for x in al)
        if has_delete or has_exec:
            start = [x for x in a if not _is_flag(x)][:1]
            broad = bool(start) and (_ROOTISH.match(start[0]) is not None or start[0].startswith("~"))
            if has_delete:
                v.add(HIGH if broad else MEDIUM, "find-delete", "It deletes every file that matches" + (" starting at the root or home folder." if broad else "."))
            if has_exec:
                inner = " ".join(a[al.index("-exec") + 1:] if "-exec" in al else a[al.index("-execdir") + 1:] if "-execdir" in al else [])
                v.add(MEDIUM, "find-exec", "It runs a command on every file it finds.")
                if re.search(r"\b(rm|sh|bash|python|curl|wget|powershell)\b", inner):
                    v.add(HIGH if broad else MEDIUM, "find-exec-danger", "It runs a deleting or interpreting command on every file it finds.")
        return
    if name in ("chmod", "chown", "chgrp", "icacls", "takeown", "attrib"):
        if _has_flag(a, "R", long=("--recursive",)) or "/t" in al:
            targets = [x for x in a if not _is_flag(x) and not re.match(r"^[0-7]{3,4}$|^[ugoa]*[+-=][rwxXst]+$", x)]
            broad = any(_ROOTISH.match(t) or t.startswith("~") for t in targets)
            v.add(HIGH if broad else MEDIUM, "perm-recursive", "It changes permissions or owners across a whole folder tree.")
        if any(re.match(r"^0?777$|^a\+rwx$|^o\+w$", x) for x in a):
            v.add(MEDIUM, "perm-open", "It makes files writable by everyone.")
        return

    # --- network ---
    if name in DOWNLOADERS:
        upload = (_has_flag(a, "F", "T", long=("--upload-file", "--form", "--data-binary", "--data", "--data-raw", "--data-urlencode", "--post-file", "--post-data", "--body-file"))
                  or any(x.startswith("@") or ("=@" in x) for x in a) or any(x in ("-d",) for x in al) or "-x" in al and any(m in al for m in ("post", "put")))
        if upload:
            v.add(MEDIUM, "upload", "It sends a file or data to a web address.")
        _sensitive(v, a, ctx)
        return
    if name in ("nc", "ncat", "netcat", "socat", "telnet"):
        if any(x in ("-e", "-c", "--exec", "--sh-exec") or x.startswith("exec:") for x in al):
            v.add(HIGH, "reverse-shell", "It opens a network connection that hands over a shell.")
        else:
            v.add(MEDIUM, "raw-network", "It opens a raw network connection.")
        return
    if name in ("scp", "sftp", "rsync", "ssh", "ftp", "tftp", "sshpass", "rclone", "mega-put", "gsutil", "aws", "az", "gcloud"):
        remote = any((":" in x and not x.startswith("-") and not re.match(r"^[A-Za-z]:[\\/]", x)) or "@" in x for x in a) or name in ("ssh", "ftp", "sftp", "rclone", "aws", "az", "gcloud", "gsutil")
        if remote:
            v.add(MEDIUM, "remote", f"It connects to another machine or a cloud service ({name}).")
        _sensitive(v, a, ctx)
        return

    # --- version control ---
    if name == "git":
        sub = next((x for x in al if not _is_flag(x)), "")
        rest = al[al.index(sub) + 1:] if sub in al else []
        if sub == "push":
            if _has_flag(a, "f", long=("--force", "--force-with-lease", "--delete", "--mirror")) or any(x.startswith("+") and ":" not in x[:1] for x in rest):
                v.add(HIGH, "git-force-push", "It overwrites or deletes history on the remote (git push --force / --delete).")
            else:
                v.add(MEDIUM, "git-push", "It sends commits to a remote repository.")
        elif sub == "reset" and "--hard" in rest:
            v.add(MEDIUM, "git-reset-hard", "It throws away uncommitted changes (git reset --hard).")
        elif sub == "clean" and _has_flag(rest, "f", "d", "x", long=("--force",)):
            v.add(MEDIUM, "git-clean", "It deletes untracked files (git clean -f).")
        elif sub in ("filter-branch", "filter-repo"):
            v.add(HIGH, "git-rewrite", "It rewrites the whole history of the repository.")
        elif sub == "config" and any("credential" in x or "sshcommand" in x or "hookspath" in x for x in rest):
            v.add(HIGH, "git-config", "It changes how git handles credentials, ssh or hooks.")
        elif sub in ("checkout", "restore") and ("--" in rest or "." in rest):
            v.add(MEDIUM, "git-discard", "It discards changes in the working folder.")
        elif sub == "remote" and any(x in rest for x in ("add", "set-url")):
            v.add(MEDIUM, "git-remote", "It changes where the repository sends its commits.")
        return

    # --- containers and packages ---
    if name in ("docker", "podman", "nerdctl"):
        if any(x in al for x in ("--privileged", "--pid=host", "--net=host", "--network=host", "--cap-add=all", "--cap-add=sys_admin")) or any(re.match(r"^-?-?v?=?(/|[a-z]:\\?)(:|$)", x) for x in al) \
                or any(x.startswith("/var/run/docker.sock") or "docker.sock" in x for x in a) or any(re.match(r"^/:/", x) or x.startswith("/:") for x in a):
            v.add(HIGH, "container-escape", "It starts a container with access to the host (privileged, host namespaces, the whole disk or the Docker socket).")
        elif any(x in al for x in ("rm", "rmi", "prune", "kill", "stop")):
            v.add(MEDIUM, "container-remove", "It stops or removes containers or images.")
        return
    if name in ("pip", "pip3", "npm", "pnpm", "yarn", "gem", "cargo", "go", "composer", "choco", "winget", "apt", "apt-get", "brew", "scoop", "dnf", "yum", "pacman"):
        installing = any(x in al for x in ("install", "i", "add", "get", "-s"))
        if installing:
            from_url = any(re.match(r"^(https?://|git\+|ssh://|file:|[A-Za-z]:\\)", x, re.I) for x in a) or any(x.startswith("--index-url") or x.startswith("--registry") or x == "--extra-index-url" for x in al)
            glob = name in ("npm", "pnpm", "yarn") and any(x in al for x in ("-g", "--global"))
            v.add(HIGH if (from_url and name in ("pip", "pip3", "npm", "pnpm", "yarn")) else MEDIUM, "install", "It installs software" + (" from an address outside the normal package index." if from_url else (" for the whole machine." if glob else ".")))
        if name in ("apt", "apt-get", "dnf", "yum", "pacman", "choco", "winget") and any(x in al for x in ("remove", "purge", "uninstall", "autoremove")):
            v.add(MEDIUM, "uninstall", "It removes installed software.")
        return

    # --- persistence and defences ---
    if name == "crontab" and "-l" not in al:
        v.add(HIGH, "persist-cron", "It changes the scheduled jobs of the machine (crontab).")
        return
    if name == "schtasks":
        v.add(HIGH if "/create" in al or "/change" in al else MEDIUM, "persist-task", "It creates or changes a scheduled task.")
        return
    if name == "systemctl" or name == "launchctl" or name == "sc":
        if any(x in al for x in ("enable", "disable", "mask", "load", "create", "config", "start", "stop", "bootstrap")):
            v.add(MEDIUM, "service", "It starts, stops or changes a system service.")
        return
    if name == "reg":
        v.add(HIGH if any(x in al for x in ("add", "import")) and re.search(r"\\(run|runonce|winlogon)", " ".join(al)) else MEDIUM, "registry", "It changes the Windows registry.")
        return
    if name in ("iptables", "ufw", "nft", "netsh", "firewall-cmd", "pfctl"):
        v.add(HIGH if any(x in al for x in ("off", "disable", "flush", "-f", "advfirewall")) else MEDIUM, "firewall", "It changes the firewall.")
        return
    if name in ("kill", "killall", "pkill", "taskkill", "stop-process"):
        if any(x in al for x in ("-9", "-kill", "/f", "-force", "-sigkill")) or _has_flag(a, "9"):
            v.add(MEDIUM, "kill", "It force-stops running programs.")
        return
    if name in ("history", "unset") and any(x in al for x in ("-c", "histfile", "histsize")):
        v.add(HIGH, "hide-tracks", "It erases the shell's history.")
        return
    if name in ("shutdown", "reboot", "halt", "poweroff", "init"):
        v.add(HIGH, "power", "It shuts down or restarts the machine.")
        return
    if name in ("mount", "umount", "diskutil", "mountvol"):
        v.add(MEDIUM, "mount", "It mounts or unmounts a disk.")
        return
    if name in ("tar", "zip", "7z", "7za", "rar", "compress-archive"):
        targets = [x for x in a if not _is_flag(x)]
        if any(_ROOTISH.match(t) or t.startswith("~") for t in targets):
            v.add(MEDIUM, "archive-broad", "It packs up a whole home folder, drive or root.")
        _sensitive(v, a, ctx)
        return

    # --- anything else: look at what it names ---
    _sensitive(v, a, ctx)


def _recurse_text(v: ShellVerdict, text: str, ctx: _Ctx) -> None:
    """Read the text of a nested script (bash -c, $( ), a script piped in)."""
    if ctx.depth >= _MAX_DEPTH:
        v.add(HIGH, "too-deep", "The command nests scripts too deeply to read.")
        v.opaque = True
        return
    sub = ShellVerdict()
    _analyze_text(sub, text, ctx.child())
    v.extend(sub)


def _analyze_text(v: ShellVerdict, text: str, ctx: _Ctx) -> None:
    if len(text) > _MAX_TEXT:
        v.add(MEDIUM, "very-long", "The command is very long, so it was only partly read.")
        text = text[:_MAX_TEXT]
    pipelines, subs = tokenize(text, ctx.depth)
    for s in subs:
        _recurse_text(v, s, ctx)
    for pl in pipelines:
        names_before: List[str] = []
        for cmd in pl.commands:
            for var, val in cmd.assigns.items():
                ctx.vars[var] = val
            if not cmd.words:
                for op, target in cmd.redirects:
                    _redirect(v, op, target, ctx)
                continue
            first = cmd.words[0]
            raw_name = first.text
            name = _base_name(raw_name)
            if first.dynamic or raw_name.startswith("$"):
                m = re.match(r"^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$", raw_name)
                if m and ctx.vars.get(m.group(1), _UNKNOWN_VALUE) != _UNKNOWN_VALUE:     # X=rm; $X ...: read it as rm
                    name = _base_name(ctx.vars[m.group(1)])
                else:
                    v.add(HIGH, "dynamic-command", "The name of the command is built at run time (from a variable or a substitution), so it cannot be read in advance.")
                    v.opaque = True
                    for op, target in cmd.redirects:
                        _redirect(v, op, target, ctx)
                    continue
            args = [w.text for w in cmd.words[1:]]
            dyn = any(w.dynamic for w in cmd.words[1:])
            _direct = _direct_script(raw_name)
            if _direct:
                _run_script(v, _direct[0], _direct[1], ctx)
            if (name in SHELLS or name in INTERPRETERS or name in ("source", ".")) and "<(…)" in args:
                # bash <(curl ...): a program made by another command is run, the same as curl ... | bash
                if any(re.search(r"(?<![\w-])(%s)(?![\w-])" % "|".join(sorted(DOWNLOADERS)), s, re.I) for s in subs):
                    v.add(HIGH, "download-exec", "It runs a script downloaded from the web (bash <(curl ...)).")
                else:
                    v.add(MEDIUM, "pipe-exec", "It runs a script produced by another command.")
            _judge(v, name, args, dyn, names_before, ctx)
            for op, target in cmd.redirects:
                _redirect(v, op, target, ctx)
            names_before.append(name)


def _redirect(v: ShellVerdict, op: str, target: str, ctx: _Ctx) -> None:
    if op not in (">", ">>"):
        return
    if _STARTUP_FILES.search(target):
        v.add(HIGH, "write-startup", "It writes to a file that runs at login or startup (a shell profile, cron, authorized_keys, a service file).")
    elif _SENSITIVE_WORDS.search(target):
        v.add(HIGH, "write-secret", "It writes to a file that usually holds secrets.")
    elif target.startswith("/dev/") and not target.startswith(("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")):
        v.add(HIGH, "write-device", "It writes straight onto a device.")
    if ctx.protected_check is not None:
        try:
            hit = ctx.protected_check(os.path.expanduser(target))
        except Exception:  # noqa: BLE001
            hit = None
        if hit:
            v.add(HIGH, "protected-path", f"It writes to a protected path ({hit}).")


# ---------------------------------------------------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------------------------------------------------

def _run(cmd: object, protected_check=None, scripts: Optional[Dict[str, str]] = None) -> Tuple[ShellVerdict, _Ctx]:
    v = ShellVerdict()
    ctx = _Ctx(protected_check, 0, scripts)
    try:
        if isinstance(cmd, (list, tuple)):
            words = [str(x) for x in cmd]
            if not words:
                return v, ctx
            name = _base_name(words[0])
            args = words[1:]
            _direct = _direct_script(words[0])
            if _direct:
                _run_script(v, _direct[0], _direct[1], ctx)
            # a plain argument list is one command whose words are exactly these (no shell reads it), unless it is a script
            _judge(v, name, args, False, [], ctx)
        else:
            _analyze_text(v, str(cmd), ctx)
    except Exception:  # noqa: BLE001 -- a reader that fails must not become an excuse to run something unread
        v.add(HIGH, "unreadable", "The command could not be read, so it was treated as risky.")
        v.opaque = True
    return v, ctx


def analyze_command(cmd: object, protected_check=None, scripts: Optional[Dict[str, str]] = None) -> ShellVerdict:
    """
    Read a shell command: a list of words (as the shell tool takes it) or one string. ``protected_check`` is an optional
    callable(path text) -> the protected pattern it matches, or None (see core/security/protected_paths.py). ``scripts`` maps a script
    path, as the command writes it, to that file's text: a command that runs one of them is judged by what the file says as well.
    """
    return _run(cmd, protected_check, scripts)[0]


def inspect_command(cmd: object) -> Dict[str, List[str]]:
    """What a command refers to, for a caller that can look at files: the script paths it runs, the files it downloads, its words."""
    _, ctx = _run(cmd)
    return {"scripts": list(dict.fromkeys(ctx.wanted)), "downloads": list(dict.fromkeys(ctx.download_targets)), "words": ctx.words[:_MAX_WORDS]}
