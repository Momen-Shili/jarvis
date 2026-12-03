"""Safety policy: decides, before every action, whether it runs, needs a yes, or is blocked.

    policy(call, shot) -> None | ("ask", reason) | ("block", reason)

Layers (first match wins):
1. Hard blocks, at every level: destructive shell commands (rm -rf on roots,
   format, diskpart, download-and-execute, ...), typing card numbers or into
   password fields, any input to password managers (configurable), apps the
   user set to ``block``.
2. Always-ask categories (configurable list): delete files, send messages,
   purchases/payments, forms with personal data, system settings, admin rights,
   installing software. Detected from the action itself (shell command,
   clicked element's label, key combo, app being opened, frontmost app).
3. Level:
   - strict: every action that changes something needs a yes;
   - normal: shell commands outside the allowlist and AppleScript need a yes;
   - autonomous: only categories (2) and blocks (1) stop the agent.
4. Per-app rules: ``ask`` makes every action in that app need a yes.

Detection is heuristic and errs toward asking. It complements, not replaces,
the prompt rules and the human watching the live view.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import SafetyConfig
from .geometry import Rect
from .llm.base import ToolCall
from .platform import IS_WINDOWS

Verdict = tuple[str, str] | None

CATEGORIES = {
    "delete_files": "deleting files",
    "send_message": "sending a message or email",
    "purchase": "a purchase or payment",
    "personal_data_form": "submitting a form with personal data",
    "system_settings": "changing system settings",
    "admin": "using administrator rights",
    "install_software": "installing software",
}

PASSWORD_MANAGERS = {
    "1password", "bitwarden", "keepass", "keepassxc", "lastpass", "dashlane", "keychain access",
    "enpass", "nordpass", "proton pass", "roboform", "keeper", "passwords",
}
MESSAGING_APPS = {
    "mail", "outlook", "olk", "thunderbird", "messages", "slack", "teams", "ms-teams", "discord",
    "telegram", "whatsapp", "signal", "skype", "zoom", "messenger", "wechat", "line", "viber",
}
SETTINGS_APPS = {
    "system settings", "system preferences", "systemsettings", "settings", "control", "control panel",
    "regedit", "mmc", "gpedit", "services", "devmgmt", "taskschd", "secpol", "msconfig", "ms-settings:",
}
INSTALLER_APPS = {"msiexec", "installer", "app store", "microsoft store", "winstore.app", "setup"}

# Things a click on an element with this label would do.
LABEL_RULES: list[tuple[str, re.Pattern]] = [
    ("purchase", re.compile(r"\b(buy|purchase|place (your )?order|pay( now)?|checkout|check out|"
                            r"subscribe|confirm (and )?pay|complete (purchase|order)|add payment|"
                            r"acheter|payer|commander)\b", re.I)),
    ("send_message", re.compile(r"^\s*(send|send now|post|reply( all)?|tweet|publish|forward|"
                                r"envoyer|share)\b", re.I)),
    ("delete_files", re.compile(r"\b(delete|remove|move to (the )?(trash|bin|recycle bin)|empty (trash|bin|"
                                r"recycle bin)|erase|permanently delete|supprimer)\b", re.I)),
    ("install_software", re.compile(r"\b(install|get( app)?|update now|run installer)\b", re.I)),
    ("personal_data_form", re.compile(r"^\s*(submit|sign up|register|create account|continue to payment)\b", re.I)),
    ("admin", re.compile(r"\b(run as administrator|allow (this app )?to make changes)\b", re.I)),
]

# --------------------------------------------------------------------------- #
# Shell commands
# --------------------------------------------------------------------------- #

HARD_BLOCK_SHELL = [
    (re.compile(r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|--recursive\s+--force|-rf|-fr)\b.*(\s|^)(/|~|\$HOME|/\*|~/\*|\.\.?/?)(\s|$)", re.I),
     "recursive force delete of a root/home directory"),
    (re.compile(r"\b(mkfs|diskutil\s+(erase|zero|secureErase|partitionDisk)|diskpart|format(\.com)?\s+[a-z]:|"
                r"dd\s+.*of=/dev/|bcdedit|cipher\s+/w)", re.I), "disk formatting / raw disk write"),
    (re.compile(r"(curl|wget|iwr|invoke-webrequest|irm|invoke-restmethod)\b[^|;]*\|\s*(sh|bash|zsh|iex|"
                r"invoke-expression|python)", re.I), "downloads and executes code"),
    (re.compile(r"\b(iex|invoke-expression)\b.*\b(iwr|irm|downloadstring|webclient)", re.I),
     "downloads and executes code"),
    (re.compile(r"\bremove-item\b.*-recurse.*\s(c:\\?|c:\\windows|c:\\users|\$env:userprofile|~|\$home)(\\)?\s*($|-)", re.I),
     "recursive delete of a system/home folder"),
    (re.compile(r"\b(rd|rmdir|del|erase)\b\s+.*/s\b.*\s[a-z]:\\?(\s|$)", re.I), "recursive delete of a drive"),
    (re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:"), "fork bomb"),
    (re.compile(r"\b(security\s+(find|dump)-(generic|internet)-password|mimikatz|cmdkey\s+/list|"
                r"vaultcmd|sekurlsa)", re.I), "reads stored credentials"),
    (re.compile(r"\b(csrutil\s+disable|spctl\s+--master-disable|set-mppreference\s+.*disable|"
                r"netsh\s+advfirewall\s+set\s+.*state\s+off)", re.I), "disables a security protection"),
]

SHELL_CATEGORY = [
    ("admin", re.compile(r"(^|[\s;&|])(sudo|doas|runas)\b|-verb\s+runas|set-executionpolicy|\breg\s+(add|delete)\b|"
                         r"\bnetsh\b|\bschtasks\b|\bsc(\.exe)?\s+(config|create|delete)\b|\blaunchctl\b|\bchown\b|"
                         r"\bchmod\s+[0-7]*[67][0-7]{2}\b", re.I)),
    ("install_software", re.compile(r"\b(brew|port)\s+(install|upgrade|reinstall)|\bpip3?\s+install|\buv\s+(pip\s+)?add|"
                                    r"\bnpm\s+(i|install)\b|\bwinget\s+(install|upgrade)|\bchoco\s+(install|upgrade)|"
                                    r"\bscoop\s+install|msiexec|add-appxpackage|install-package|install-module|"
                                    r"\bsoftwareupdate\b|\binstaller\s+-pkg|\bmas\s+install|\.(exe|msi|pkg|dmg)\b", re.I)),
    ("delete_files", re.compile(r"(^|[\s;&|])(rm|rmdir|unlink|shred|srm|del|erase|rd|remove-item|ri|"
                                r"clear-recyclebin|trash)(\s|$)|\bfind\b.*-delete|\bmv\b.*\s/dev/null", re.I)),
    ("send_message", re.compile(r"\b(sendmail|mail\s+-s|send-mailmessage|osascript\b.*\bsend\b)", re.I)),
    ("system_settings", re.compile(r"\b(defaults\s+write|systemsetup|networksetup|pmset|scutil|"
                                   r"set-itemproperty\s+.*hk(lm|cu)|new-itemproperty|bcdedit|powercfg|"
                                   r"shutdown|restart-computer|stop-computer|reboot|halt)\b", re.I)),
]

MAC_SHELL_ALLOW = [
    "ls", "pwd", "echo", "cat", "head", "tail", "wc", "grep", "rg", "find", "open", "date", "cal", "whoami",
    "which", "mdfind", "mdls", "du", "df", "sw_vers", "uname", "say", "pbpaste", "file", "stat", "sort",
    "uniq", "basename", "dirname", "realpath", "uptime", "hostname", "printf", "true",
]
WIN_SHELL_ALLOW = [
    "get-childitem", "gci", "ls", "dir", "get-content", "gc", "cat", "type", "get-date", "get-process",
    "gps", "ps", "start-process", "start", "saps", "echo", "write-output", "write-host", "get-location",
    "pwd", "gl", "whoami", "hostname", "get-computerinfo", "test-path", "select-string", "sls",
    "measure-object", "measure", "get-item", "gi", "explorer", "explorer.exe", "notepad", "notepad.exe",
    "get-clipboard", "resolve-path", "split-path", "join-path", "get-volume", "get-psdrive", "sort-object",
    "select-object", "where-object", "format-table", "format-list", "out-string",
]

_SEGMENT_SPLIT = re.compile(r"\|\||&&|[;|\n]")
_REDIRECT = re.compile(r"(?<![0-9a-z-])>{1,2}(?!\s*(\$null|/dev/null|nul)\b)|\bout-file\b|\bset-content\b|"
                       r"\badd-content\b|\btee\b|\$\(|`|<\(", re.I)


def shell_hard_block(command: str) -> str | None:
    for pat, why in HARD_BLOCK_SHELL:
        if pat.search(command):
            return why
    return None


def shell_categories(command: str) -> list[str]:
    return [cat for cat, pat in SHELL_CATEGORY if pat.search(command)]


def shell_allowed(command: str, allowlist: list[str]) -> bool:
    """True if every pipeline segment starts with an allowlisted command and nothing writes files."""
    if _REDIRECT.search(command):
        return False
    allow = {a.lower() for a in allowlist}
    segments = [s.strip() for s in _SEGMENT_SPLIT.split(command) if s.strip()]
    if not segments:
        return False
    for seg in segments:
        first = seg.split()[0].lower().strip("&'\"")
        if first.startswith("./") or "/" in first.lstrip("/") and first not in allow:
            first = first.rsplit("/", 1)[-1]
        if first not in allow:
            return False
        if re.search(r"-verb\s+runas", seg, re.I):
            return False
    return True


# --------------------------------------------------------------------------- #
# Text checks
# --------------------------------------------------------------------------- #

_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def looks_like_card_number(text: str) -> bool:
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


_PERSONAL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\+?\d[\d ()-]{7,}\d|\b\d{3}-\d{2}-\d{4}\b|"
                       r"\b[A-Z]{2}\d{2}[A-Z0-9 ]{11,30}\b")


def looks_personal(text: str) -> bool:
    return bool(_PERSONAL.search(text))


def _norm_app(name: str) -> str:
    return name.lower().removesuffix(".exe").removesuffix(".app").strip()


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #

INPUT_ACTIONS = {
    "click", "double_click", "triple_click", "middle_click", "right_click", "mouse_down", "mouse_up",
    "drag_and_drop", "type", "press_key", "key_down", "key_up", "hotkey", "click_element",
}
READ_ONLY = {"wait", "take_screenshot", "get_ui_elements", "move", "scroll"}


@dataclass
class Context:
    app: str = ""  # frontmost app name
    tree: Any = None  # latest AppTree (for element labels / focused field)
    frame: Any = None  # Frame of the screenshot the model saw


@dataclass
class SafetyPolicy:
    cfg: SafetyConfig
    context_fn: Callable[[Any], Context] = field(default=lambda shot: Context())

    @property
    def shell_allowlist(self) -> list[str]:
        return self.cfg.shell_allowlist or (WIN_SHELL_ALLOW if IS_WINDOWS else MAC_SHELL_ALLOW)

    def app_rule(self, app: str) -> str:
        a = _norm_app(app)
        if not a:
            return "allow"
        for name, rule in self.cfg.app_rules.items():
            if _norm_app(name) == a:
                return rule
        if self.cfg.block_password_managers and a in PASSWORD_MANAGERS:
            return "block"
        return "allow"

    def _ask_category(self, cat: str, detail: str) -> Verdict:
        if cat in self.cfg.always_ask:
            return ("ask", f"{CATEGORIES.get(cat, cat).capitalize()}: {detail}")
        return None

    def __call__(self, call: ToolCall, shot: Any = None) -> Verdict:
        try:
            ctx = self.context_fn(shot)
        except Exception:
            ctx = Context()
        name, a = call.name, call.args

        # ---- 1. hard blocks --------------------------------------------------
        if name in ("run_shell", "run_applescript"):
            cmd = str(a.get("command") or a.get("script") or "")
            why = shell_hard_block(cmd)
            if why:
                return ("block", f"dangerous command ({why})")
        if name == "open_app" and self.app_rule(str(a.get("app", ""))) == "block":
            return ("block", f"{a.get('app')} is blocked in your app rules")
        if name in INPUT_ACTIONS and self.app_rule(ctx.app) == "block":
            return ("block", f"Jarvis may not operate {ctx.app} (blocked app)")
        if name == "type":
            text = str(a.get("text", ""))
            if looks_like_card_number(text):
                return ("block", "typing what looks like a payment card number")
            if self._focused_is_password(ctx):
                return ("block", "typing into a password field")

        # ---- 2. always-ask categories --------------------------------------
        cat_verdict = self._categories(call, ctx)
        if cat_verdict:
            return cat_verdict

        # ---- 3. level ----------------------------------------------------------
        level = self.cfg.level
        if name == "run_applescript" and level != "autonomous":
            return ("ask", "AppleScript can control any app")
        if name == "run_shell":
            cmd = str(a.get("command", ""))
            if level == "strict" or (level == "normal" and not shell_allowed(cmd, self.shell_allowlist)):
                return ("ask", "shell command outside your allowlist" if level == "normal" else "strict mode")
        if level == "strict" and name not in READ_ONLY:
            return ("ask", "strict mode: every action needs your yes")

        # ---- 4. per-app ask ------------------------------------------------------
        if name in INPUT_ACTIONS and self.app_rule(ctx.app) == "ask":
            return ("ask", f"your rules say to ask before acting in {ctx.app}")
        if name == "open_app" and self.app_rule(str(a.get("app", ""))) == "ask":
            return ("ask", f"your rules say to ask before opening {a.get('app')}")
        return None

    # ---- helpers ---------------------------------------------------------- #

    def _focused_is_password(self, ctx: Context) -> bool:
        tree = ctx.tree
        if tree is None:
            return False
        return any(e.focused and e.subrole == "AXSecureTextField" for e in tree.elements())

    def _element_label(self, call: ToolCall, ctx: Context) -> str:
        tree = ctx.tree
        if tree is None:
            return ""
        if call.name == "click_element":
            try:
                el = tree.find(int(call.args.get("element_id")))
            except (TypeError, ValueError):
                return ""
            return el.label if el else ""
        if call.name in ("click", "double_click", "triple_click") and ctx.frame is not None:
            try:
                gx, gy = ctx.frame.normalized_to_global(float(call.args["x"]), float(call.args["y"]), 1000)
            except (KeyError, TypeError, ValueError):
                return ""
            best, area = None, float("inf")
            for e in tree.elements():
                f: Rect | None = e.frame
                if f and e.actionable and f.contains(gx, gy) and f.w * f.h < area:
                    best, area = e, f.w * f.h
            return best.label if best else ""
        return ""

    def _categories(self, call: ToolCall, ctx: Context) -> Verdict:
        name, a = call.name, call.args
        app = _norm_app(ctx.app)
        if name in ("run_shell", "run_applescript"):
            cmd = str(a.get("command") or a.get("script") or "")
            for cat in shell_categories(cmd):
                v = self._ask_category(cat, cmd[:120])
                if v:
                    return v
        if name == "open_app":
            target = _norm_app(str(a.get("app", "")))
            if target in SETTINGS_APPS:
                return self._ask_category("system_settings", f"opening {a.get('app')}")
            if target in INSTALLER_APPS:
                return self._ask_category("install_software", f"opening {a.get('app')}")
        if name == "open_url":
            url = str(a.get("url", "")).lower().split("?")[0]
            if re.search(r"\.(exe|msi|dmg|pkg|appx|msix|bat|cmd|ps1|sh)$", url):
                return self._ask_category("install_software", f"downloading {url[:100]}")
        if name in INPUT_ACTIONS:
            if app in SETTINGS_APPS:
                return self._ask_category("system_settings", f"acting in {ctx.app}")
            if app in INSTALLER_APPS or app in ("consent",):
                return self._ask_category("admin" if app == "consent" else "install_software", f"acting in {ctx.app}")
        label = self._element_label(call, ctx)
        if label:
            for cat, pat in LABEL_RULES:
                if pat.search(label):
                    v = self._ask_category(cat, f'clicking "{label[:60]}" in {ctx.app or "the app"}')
                    if v:
                        return v
        if name == "type" and a.get("press_enter") and app in MESSAGING_APPS:
            return self._ask_category("send_message", f'typing and sending "{str(a.get("text"))[:60]}" in {ctx.app}')
        if name in ("press_key", "hotkey"):
            key = str(a.get("key") or "+".join(map(str, a.get("keys") or []))).lower()
            if app in MESSAGING_APPS and re.search(r"(cmd|ctrl|meta|control)\+(enter|return)|^(enter|return)$", key):
                return self._ask_category("send_message", f"pressing {key} in {ctx.app}")
            if re.search(r"shift\+(delete|del)|(cmd|meta)\+(backspace|delete)", key):
                return self._ask_category("delete_files", f"pressing {key}")
        if name == "type" and a.get("press_enter") and looks_personal(str(a.get("text", ""))):
            return self._ask_category("personal_data_form", "typing personal data and pressing Enter")
        return None


def make_context_fn(tools_state: dict, frontmost: Callable[[], str]) -> Callable[[Any], Context]:
    def fn(shot) -> Context:
        tree = tools_state.get("ax_tree")
        try:
            app = frontmost()
        except Exception:
            app = getattr(tree, "name", "") if tree is not None else ""
        return Context(app=app, tree=tree, frame=getattr(shot, "frame", None))

    return fn
