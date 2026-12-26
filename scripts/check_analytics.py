#!/usr/bin/env python3
"""Static checker for Roblox AnalyticsService calls in .lua / .luau files.

Usage: python3 check_analytics.py <folder or file> [more paths ...]

Exit codes: 0 = no errors (warnings are possible), 1 = errors found,
2 = could not run (bad path, or no Lua files).

It reads code as tokens, so comments, strings and multi-line calls are handled,
but it does not run the game. It checks calls on AnalyticsService and on the
wrapper from this skill (a module named "Analytics"). To silence one finding,
put `-- analytics-ignore` on the same line or on the line above.
"""

import argparse
import os
import re
import sys
from collections import namedtuple

SKIP_DIRS = {
    ".git", "node_modules", "_index", "packages", "serverpackages",
    "devpackages", "roblox_packages",
}
CLIENT_DIRS = {
    "client", "starterplayerscripts", "startercharacterscripts",
    "startergui", "replicatedfirst",
}
MAX_EVENTS, MAX_FUNNELS, MAX_TRANSACTION_TYPES, MAX_SKUS, MAX_STEP = 100, 10, 20, 100, 100
CURRENCIES_SAFE, CURRENCIES_MAX = 5, 10  # the Roblox docs give both numbers

DEPRECATED = {
    "FireCustomEvent": "use LogCustomEvent",
    "FireInGameEconomyEvent": "use LogEconomyEvent",
    "FirePlayerProgressionEvent": "use LogFunnelStepEvent for level progress",
    "FireEvent": "use LogCustomEvent or LogEconomyEvent",
    "FireLogEvent": "remove it",
}


def spec(kind, required, *params):
    return {"kind": kind, "required": required, "params": params}


SERVICE_METHODS = {
    "LogOnboardingFunnelStepEvent": spec(
        "onboarding", 2, "player", "step", "stepName", "fields"),
    "LogFunnelStepEvent": spec(
        "funnel", 2, "player", "funnel", "session", "step", "stepName", "fields"),
    "LogEconomyEvent": spec(
        "economy", 6, "player", "flow", "currency", "amount", "balance",
        "transaction", "sku", "fields"),
    "LogCustomEvent": spec("custom", 2, "player", "event", "value", "fields"),
    "LogJourneyEvent": spec("journey", 3, "player", "journey", "node", "session", "fields"),
}
for _name in ("LogProgressionStartEvent", "LogProgressionCompleteEvent", "LogProgressionFailEvent"):
    SERVICE_METHODS[_name] = spec(
        "progression", 3, "player", "path", "level", "levelName", "fields")
SERVICE_METHODS["LogProgressionEvent"] = spec(
    "progression", 4, "player", "path", "status", "level", "levelName", "fields")

WRAPPER_METHODS = {
    "logOnboardingStep": spec("onboarding", 2, "player", "step", "stepName", "fields"),
    "logFunnelStep": spec(
        "funnel", 4, "player", "funnel", "session", "step", "stepName", "fields"),
    "logSource": spec(
        "economy", 5, "player", "currency", "amount", "balance", "transaction", "sku", "fields"),
    "logSink": spec(
        "economy", 5, "player", "currency", "amount", "balance", "transaction", "sku", "fields"),
    "logCustom": spec("custom", 2, "player", "event", "value", "fields"),
}

# Real members that are not logging calls, so they are not reported as unknown.
OTHER_MEMBERS = {
    "GetPlayerSegmentsAsync", "GetPropertyChangedSignal", "GetAttribute", "SetAttribute",
    "GetAttributes", "GetAttributeChangedSignal", "IsA", "GetFullName", "FindFirstChild",
    "WaitForChild", "GetChildren", "GetDescendants", "IsDescendantOf", "IsAncestorOf",
    "AddTag", "RemoveTag", "HasTag", "GetTags", "FindFirstChildOfClass",
    "FindFirstChildWhichIsA",
}

NAME_PARAMS = {
    "event": "event name", "funnel": "funnel name", "currency": "currency name",
    "journey": "journey name",
}
RECURRING = re.compile(
    r"shop|store|checkout|purchase|buy|cart|upgrade|trade|trading|craft|gacha|spin", re.I)

Token = namedtuple("Token", "kind text line col value")
Finding = namedtuple("Finding", "path line col level rule message")


# --------------------------------------------------------------------------
# Lexer

NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUMBER_RE = re.compile(
    r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|(?:\d[\d_]*(?:\.(?!\.)[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?[\d_]+)?")
OPERATORS = [
    "...", "..=", "//=", "::", "->", "==", "~=", "<=", ">=", "..", "//",
    "+=", "-=", "*=", "/=", "%=", "^=",
]
LONG_OPEN = re.compile(r"\[(=*)\[")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}


class LexError(Exception):
    pass


def interpolated_end(src, start):
    """Return (end index, has_expression) for a backtick string."""
    i, has_expr, size = start + 1, False, len(src)
    while i < size:
        ch = src[i]
        if ch == "\\":
            i += 2
        elif ch == "`":
            return i + 1, has_expr
        elif ch == "{":
            has_expr, depth = True, 1
            i += 1
            while i < size and depth:
                inner = src[i]
                if inner in "\"'":
                    i = quoted_end(src, i)
                    continue
                if inner == "`":
                    i, _ = interpolated_end(src, i)
                    continue
                depth += (inner == "{") - (inner == "}")
                i += 1
        else:
            i += 1
    raise LexError("unfinished ` string")


def quoted_end(src, start):
    quote, i = src[start], start + 1
    while i < len(src):
        if src[i] == "\\":
            if src.startswith("\\z", i):
                i += 2
                while i < len(src) and src[i].isspace():
                    i += 1
            else:
                i += 2
        elif src[i] == quote:
            return i + 1
        elif src[i] == "\n":
            break
        else:
            i += 1
    raise LexError("unfinished string")


def unescape(body):
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m.group(1), m.group(1)), body, flags=re.S)


def tokenize(src):
    """Return (tokens, set of lines holding an analytics-ignore comment)."""
    tokens, ignored = [], set()
    i, line, line_start, size = 0, 1, 0, len(src)
    if src.startswith("#!"):
        i = src.find("\n") if "\n" in src else size

    while i < size:
        ch = src[i]
        if ch == "\n":
            line, line_start, i = line + 1, i + 1, i + 1
            continue
        if ch.isspace():
            i += 1
            continue

        start, start_line, col = i, line, i - line_start + 1
        kind, value = "op", None
        if src.startswith("--", i):
            match = LONG_OPEN.match(src, i + 2)
            if match:
                close = src.find("]" + match.group(1) + "]", match.end())
                if close < 0:
                    raise LexError(f"line {line}: unfinished comment")
                i = close + len(match.group(1)) + 2
            else:
                newline = src.find("\n", i)
                i = size if newline < 0 else newline
            kind = "comment"
        elif ch in "\"'":
            i = quoted_end(src, i)
            kind, value = "string", unescape(src[start + 1:i - 1])
        elif ch == "`":
            i, has_expr = interpolated_end(src, i)
            kind = "interp" if has_expr else "string"
            value = unescape(src[start + 1:i - 1])
        elif ch == "[" and LONG_OPEN.match(src, i):
            match = LONG_OPEN.match(src, i)
            close = src.find("]" + match.group(1) + "]", match.end())
            if close < 0:
                raise LexError(f"line {line}: unfinished long string")
            kind, value = "string", src[match.end():close]
            i = close + len(match.group(1)) + 2
        elif NAME_RE.match(src, i):
            i, kind = NAME_RE.match(src, i).end(), "name"
        elif NUMBER_RE.match(src, i):
            i, kind = NUMBER_RE.match(src, i).end(), "number"
            text = src[start:i].replace("_", "")
            try:
                value = int(text, 0) if text[:2].lower() in ("0x", "0b") else float(text)
            except ValueError:
                value = None
        else:
            i += len(next((op for op in OPERATORS if src.startswith(op, i)), ch))

        text = src[start:i]
        newlines = text.count("\n")
        if newlines:
            line += newlines
            line_start = start + text.rfind("\n") + 1
        if kind == "comment":
            if "analytics-ignore" in text:
                ignored.update((line, line + 1))
        else:
            tokens.append(Token(kind, text, start_line, col, value))
    return tokens, ignored


# --------------------------------------------------------------------------
# One file

BINARY = {"+", "-", "*", "/", "//", "%", "^", "..", "==", "~=", "<", "<=", ">", ">=", "and", "or"}
ARITHMETIC = {"+", "-", "*", "/", "//", "%", "^"}
COMPARISON = {"==", "~=", "<", "<=", ">", ">="}
ASSIGN = {"=", "+=", "-=", "*=", "/=", "//=", "%=", "^=", "..="}
PAIRS = {"(": ")", "[": "]", "{": "}"}


class SourceFile:
    def __init__(self, path, src):
        self.path = path
        self.tokens, self.ignored = tokenize(src)
        self.match = self._match_brackets()
        self.constants = self._find_constants()

    def _match_brackets(self):
        stack, match = [], {}
        for index, token in enumerate(self.tokens):
            if token.kind != "op":
                continue
            if token.text in PAIRS:
                stack.append(index)
            elif token.text in PAIRS.values():
                if not stack or PAIRS[self.tokens[stack[-1]].text] != token.text:
                    raise LexError(f"line {token.line}: unexpected '{token.text}'")
                match[stack.pop()] = index
        if stack:
            raise LexError(f"line {self.tokens[stack[-1]].line}: bracket is never closed")
        return match

    def text(self, index):
        if 0 <= index < len(self.tokens) and self.tokens[index].kind in ("name", "op"):
            return self.tokens[index].text
        return ""

    def is_name(self, index):
        return 0 <= index < len(self.tokens) and self.tokens[index].kind == "name"

    def _expression_end(self, i):
        """Index just past the expression at i, or None if it is not simple."""
        size = len(self.tokens)
        while True:
            while self.text(i) in ("-", "not", "#"):
                i += 1
            if i >= size or self.text(i) in ("function", "if"):
                return None
            if self.text(i) in ("(", "{"):
                i = self.match[i] + 1
            else:
                i += 1
            while i < size:  # suffixes
                text = self.text(i)
                if text in (".", ":") and self.is_name(i + 1):
                    i += 2
                elif text in ("(", "[", "{"):
                    i = self.match[i] + 1
                elif self.tokens[i].kind in ("string", "interp"):
                    i += 1
                elif text == "::":
                    i += 2
                    while self.text(i) == "." and self.is_name(i + 1):
                        i += 2
                else:
                    break
            if self.text(i) not in BINARY:
                return i
            i += 1

    def _find_constants(self):
        """Names given a value exactly once: name -> (start, end) of the value."""
        writes, values = {}, {}

        def write(name):
            writes[name] = writes.get(name, 0) + 1

        for i in range(len(self.tokens)):
            text = self.text(i)
            if text == "function":  # parameters
                j = i + 1
                while self.is_name(j) or self.text(j) in (".", ":"):
                    j += 1
                if self.text(j) == "(":
                    for k in range(j + 1, self.match[j]):
                        if self.is_name(k):
                            write(self.text(k))
            elif text == "for":
                j = i + 1
                while j < len(self.tokens) and self.text(j) not in ("in", "=", "do"):
                    if self.is_name(j):
                        write(self.text(j))
                    j += 1
            elif text == "local" and self.is_name(i + 1) and self.text(i + 1) != "function":
                name, j = self.text(i + 1), i + 2
                if self.text(j) == ",":
                    while self.text(j) == "," and self.is_name(j + 1):
                        write(self.text(j + 1))
                        j += 2
                    write(name)
                    continue
                if self.text(j) == ":":  # skip a type annotation
                    j += 1
                    while j < len(self.tokens) and self.text(j) not in ("=", "local", "end", "function"):
                        j = self.match.get(j, j) + 1
                if self.text(j) == "=":
                    # The "=" itself is counted as a write below unless annotated.
                    if j != i + 2:
                        write(name)
                    end = self._expression_end(j + 1)
                    if end is not None:
                        values[name] = (j + 1, end)
                else:
                    write(name)
            elif self.is_name(i) and self.text(i + 1) in ASSIGN and self.text(i - 1) not in (".", ":"):
                write(text)
        return {name: value for name, value in values.items() if writes.get(name) == 1}

    def resolve(self, span):
        """Follow a plain local that was given a value exactly once."""
        for _ in range(5):
            start, end = span
            if end - start == 1 and self.is_name(start) and self.text(start) in self.constants:
                span = self.constants[self.text(start)]
            else:
                break
        return span

    def split(self, open_index, separators=(",",)):
        parts, start, i = [], open_index + 1, open_index + 1
        close = self.match[open_index]
        while i < close:
            if self.text(i) in separators:
                parts.append((start, i))
                start = i + 1
            i = self.match.get(i, i) + 1
        if start < close:
            parts.append((start, close))
        return parts

    def top_level(self, span):
        """Tokens of an expression that are not inside brackets."""
        i, result = span[0], []
        while i < span[1]:
            result.append(self.tokens[i])
            i = self.match.get(i, i) + 1
        return result

    def string(self, span):
        """The text of a constant string (joining literals), or None."""
        span = self.resolve(span)
        parts = []
        for offset, token in enumerate(self.tokens[span[0]:span[1]]):
            if offset % 2 == 0 and token.kind == "string":
                parts.append(token.value)
            elif not (offset % 2 == 1 and token.text == ".."):
                return None
        return "".join(parts) if parts else None

    def number(self, span):
        start, end = self.resolve(span)
        sign = 1
        if self.text(start) == "-":
            sign, start = -1, start + 1
        if end - start == 1 and self.tokens[start].kind == "number":
            value = self.tokens[start].value
            return None if value is None else sign * value
        return None

    def source(self, span):
        return "".join(t.text for t in self.tokens[span[0]:span[1]])

    def is_nil(self, span):
        return self.source(self.resolve(span)) == "nil"


SERVICE_EXPR = re.compile(
    r"""^game(?::(?:GetService|FindService)\(?["']AnalyticsService["']\)?|\.AnalyticsService)"""
    r"""(?:::[\w.]+)?$""")
WRAPPER_EXPR = re.compile(
    r"""^require\(?.*?(?:\bAnalytics|["'](?:[^"']*/)?Analytics["']\)?)\)?(?:::[\w.]+)?$""", re.S)


class Checker:
    def __init__(self):
        self.findings = []
        self.names = {key: {} for key in ("event", "funnel", "currency", "transaction", "sku")}
        self.onboarding = None
        self.steps = {}         # funnel -> {step: (step name, where)}
        self.open_funnels = set()  # funnels with a step number we could not read
        self.calls = 0
        self.unresolved = 0

    def report(self, file, index, level, rule, message):
        token = file.tokens[index]
        if token.line not in file.ignored:
            self.findings.append(Finding(file.path, token.line, token.col, level, rule, message))

    # -- finding calls ------------------------------------------------------

    def check_source(self, path, src):
        try:
            file = SourceFile(path, src)
        except LexError as err:
            self.findings.append(Finding(
                path, 1, 1, "warning", "parse", f"could not read this file, so it was not checked ({err})"))
            return

        services, wrappers = set(), set()
        # Some games have their own module with this name (Knit, for example).
        own_module = any(
            file.text(i) == "AnalyticsService" and file.text(i + 1) == "=" and file.text(i + 2) != "game"
            for i in range(len(file.tokens)))
        for name, span in file.constants.items():
            value = file.source(span)
            if SERVICE_EXPR.match(value):
                services.add(name)
            elif WRAPPER_EXPR.match(value):
                wrappers.add(name)
        if not own_module:
            services.add("AnalyticsService")

        side = client_side(path)
        remotes = self.remote_handlers(file)
        for i in range(len(file.tokens)):
            if file.text(i) not in (".", ":") or not file.is_name(i + 1):
                continue
            receiver = self.receiver(file, i, services, wrappers)
            if receiver == "service":
                self.service_member(file, i, side, remotes, services)
            elif receiver == "wrapper" and file.text(i + 1) in WRAPPER_METHODS and file.text(i + 2) == "(":
                method = file.text(i + 1)
                if file.text(i) == ":":
                    self.report(file, i + 1, "error", "call-syntax",
                                f"call the wrapper with a dot: Analytics.{method}(...)")
                else:
                    self.call(file, i + 1, method, WRAPPER_METHODS[method],
                              file.split(i + 2), side, remotes, True)

    @staticmethod
    def receiver(file, i, services, wrappers):
        name = file.text(i - 1)
        if file.is_name(i - 1):
            if file.text(i - 2) in (".", ":"):
                is_service = (name == "AnalyticsService" and file.text(i - 2) == "."
                              and file.text(i - 3) == "game")
                return "service" if is_service else None
            return "service" if name in services else "wrapper" if name in wrappers else None
        # game:GetService("AnalyticsService"):Method()
        for length in (6, 5):
            start = i - length
            if start >= 0 and file.text(start) == "game" and SERVICE_EXPR.match(file.source((start, i))):
                return "service"
        return None

    def service_member(self, file, i, side, remotes, services):
        method, at = file.text(i + 1), i + 1
        if method in DEPRECATED:
            self.report(file, at, "error", "deprecated",
                        f"{method} is deprecated: {DEPRECATED[method]}")
            return
        if method == "ApiKey":
            self.report(file, at, "warning", "deprecated", "AnalyticsService.ApiKey is deprecated")
            return
        called = file.text(i + 2) == "("
        if method not in SERVICE_METHODS:
            if called and method not in OTHER_MEMBERS:
                self.report(file, at, "error", "unknown-method",
                            f"AnalyticsService has no documented method named {method}")
            return

        info = SERVICE_METHODS[method]
        if called:
            args = file.split(i + 2)
            if file.text(i) == ".":
                if not args or not self.is_service(file, args[0], services):
                    self.report(file, at, "error", "call-syntax",
                                f"use a colon: AnalyticsService:{method}(...)")
                    return
                args = args[1:]
        else:
            # pcall(AnalyticsService.LogCustomEvent, AnalyticsService, player, ...)
            open_index = next((o for o, c in file.match.items() if o < i < c
                               and file.text(o) == "(" and file.text(o - 1) in ("pcall", "spawn", "defer")
                               and file.split(o)[0][1] == i + 2), None)
            if open_index is None:
                return
            args = file.split(open_index)[1:]
            if not args or not self.is_service(file, args[0], services):
                self.report(file, at, "error", "call-syntax",
                            "pass AnalyticsService itself as the first argument after the method")
                return
            args = args[1:]
        self.call(file, at, method, info, args, side, remotes, False)

    @staticmethod
    def is_service(file, span, services):
        text = file.source(span)
        return text in services or bool(SERVICE_EXPR.match(text))

    @staticmethod
    def remote_handlers(file):
        """(start, end, parameter names) of functions inside OnServerEvent:Connect(...)."""
        found = []
        for i in range(len(file.tokens)):
            if (file.text(i) == "OnServerEvent" and file.text(i + 2) in ("Connect", "Once")
                    and file.text(i + 3) == "(" and file.text(i + 4) == "function"
                    and file.text(i + 5) == "("):
                params = [file.text(s) for s, _ in file.split(i + 5) if file.is_name(s)]
                found.append((file.match[i + 5], file.match[i + 3], params[1:]))
        return found

    # -- checking one call --------------------------------------------------

    def call(self, file, at, method, info, args, side, remotes, wrapper):
        self.calls += 1
        params = dict(zip(info["params"], args))
        where = f"{file.path}:{file.tokens[at].line}"

        if side == "file":
            self.report(file, at, "error", "client-call",
                        f"{method} in a client script: events can only be sent from the server")
        elif side == "folder":
            self.report(file, at, "warning", "client-call",
                        f"{method} in a folder that looks client-side: events can only be sent from the server")

        # f(...) and f(g()) can supply more arguments than we can see.
        last = file.source(args[-1]) if args else ""
        open_ended = last.endswith(")") or last.endswith("...")
        if len(args) < info["required"] and not open_ended:
            missing = info["params"][len(args):info["required"]]
            self.report(file, at, "error", "missing-argument",
                        f"{method} is missing: {', '.join(missing)}")
        if len(args) > len(info["params"]):
            self.report(file, at, "error", "extra-argument",
                        f"{method} takes at most {len(info['params'])} arguments, got {len(args)}")
        if last.endswith("..."):
            args = args[:-1]
            params = dict(zip(info["params"], args))

        if info["kind"] == "progression":
            self.report(file, at, "warning", "no-chart",
                        f"{method} data does not currently display in any Roblox chart; use a funnel")

        player = params.get("player")
        if player and re.search(r"\bLocalPlayer$", file.source(file.resolve(player))):
            self.report(file, player[0], "error", "client-call",
                        "LocalPlayer only exists on the client: events can only be sent from the server")
        elif player and (file.string(player) is not None or file.number(player) is not None):
            self.report(file, player[0], "error", "wrong-type", "the first argument must be the Player")

        for param, label in NAME_PARAMS.items():
            if param in params:
                self.name(file, param, label, params[param], where)
        for param in ("transaction", "sku"):
            text = file.string(params[param]) if param in params else None
            if text is None and param == "transaction" and param in params:
                enum = re.match(r"^Enum\.AnalyticsEconomyTransactionType\.(\w+)(\.Name)?$",
                                file.source(file.resolve(params[param])))
                if enum and not enum.group(2):
                    self.report(file, params[param][0], "error", "enum-name",
                                f"transactionType must be a string: add .Name after {enum.group(1)}")
                text = enum.group(1) if enum else None
            if text:
                self.names[param].setdefault(text, where)

        self.numbers(file, method, params)
        if "session" in params or info["kind"] == "funnel":
            self.session(file, at, info, params)
        if info["kind"] in ("funnel", "onboarding"):
            self.step(file, info, params, where)
        if "fields" in params:
            self.fields(file, params["fields"], wrapper)
        self.client_values(file, params, remotes)

    def name(self, file, param, label, span, where):
        text = file.string(span)
        if text is not None:
            if not text.strip():
                self.report(file, span[0], "error", "empty-name", f"the {label} is empty")
            elif param in self.names:
                self.names[param].setdefault(text, where)
            return
        if file.number(span) is not None or file.source(span) in ("nil", "true", "false"):
            self.report(file, span[0], "error", "wrong-type", f"the {label} must be a string")
            return

        value = file.resolve(span)
        tokens = file.top_level(value)
        source = file.source(value)
        built = (any(t.text == ".." or t.kind == "interp" for t in tokens)
                 or re.match(r"^(string\.format|tostring|table\.concat)\(", source)
                 or ":format(" in source)
        if not built:
            self.unresolved += 1
            return
        unbounded = re.search(
            r"\bUserId\b|\bDisplayName\b|(?:player|plr)\.Name\b|GenerateGUID|\bos\.(?:time|clock|date)\b|\btick\(",
            source, re.I)
        if unbounded:
            self.report(file, span[0], "error", "dynamic-name",
                        f"the {label} contains {unbounded.group(0).rstrip('(')}, which creates endless "
                        "different names; use a fixed name")
        else:
            self.report(file, span[0], "warning", "dynamic-name",
                        f"the {label} is built at runtime and can use up the limit; "
                        "use a fixed name and put the changing part in a custom field")

    def numbers(self, file, method, params):
        if "amount" in params:
            span = params["amount"]
            amount = file.number(span)
            if amount is not None and amount <= 0:
                self.report(file, span[0], "error", "economy-amount",
                            "the amount must be positive, also when currency is spent")
            elif amount is None and file.text(span[0]) == "-":
                self.report(file, span[0], "warning", "economy-amount",
                            "the amount looks negative; it must be positive, also when currency is spent")
        if "balance" in params:
            balance = file.number(params["balance"])
            if balance is not None and balance < 0:
                self.report(file, params["balance"][0], "error", "economy-balance",
                            "the ending balance must be 0 or more")
        for param in ("amount", "balance", "value", "step", "level"):
            if param in params and file.string(params[param]) is not None:
                self.report(file, params[param][0], "error", "wrong-type",
                            f"{param} must be a number, not a string (check the argument order of {method})")
        if "flow" in params and file.string(params["flow"]) is not None:
            self.report(file, params["flow"][0], "warning", "wrong-type",
                        "flowType should be Enum.AnalyticsEconomyFlowType.Source or .Sink")

    def session(self, file, at, info, params):
        funnel = info["kind"] == "funnel"
        span = params.get("session")
        if span is None or file.is_nil(span):
            name = file.string(params["funnel"]) if funnel and "funnel" in params else None
            if name and RECURRING.search(name):
                self.report(file, at, "warning", "funnel-session",
                            f'funnel "{name}" looks like it can happen more than once per player; without a '
                            "session id, repeat attempts are ignored")
            return
        if file.number(span) is not None:
            self.report(file, span[0], "error", "funnel-session",
                        "the session id must be a string or nil, and it comes before the step number")
        elif file.string(span) is not None:
            self.report(file, span[0], "warning", "funnel-session",
                        "the session id is a fixed string, so every attempt looks like the same one")
        elif re.search(r"(?:GenerateGUID|\.newSessionId)\([^()]*\)$", file.source(span)):
            self.report(file, span[0], "error", "funnel-session",
                        "a new session id is made inside this call, so steps can never be linked; "
                        "create it once per attempt and reuse it")

    def step(self, file, info, params, where):
        if info["kind"] == "onboarding":
            key = None
            self.onboarding = self.onboarding or where
        else:
            key = file.string(params["funnel"]) if "funnel" in params else None
            if key is None:
                return
        if "step" not in params:
            self.open_funnels.add(key)
            return
        step = file.number(params["step"])
        if step is None:
            self.open_funnels.add(key)
            return
        if step != int(step) or not 1 <= step <= MAX_STEP:
            self.report(file, params["step"][0], "error", "funnel-step",
                        f"the step must be a whole number from 1 to {MAX_STEP}")
            return
        label = file.string(params["stepName"]) if "stepName" in params else None
        steps = self.steps.setdefault(key, {})
        previous = steps.get(int(step))
        if previous and label and previous[0] and previous[0] != label:
            self.report(file, params["step"][0], "warning", "funnel-step",
                        f'step {int(step)} is "{label}" here but "{previous[0]}" at {previous[1]}')
        if not previous or (label and not previous[0]):
            steps[int(step)] = (label, where, file, params["step"][0])

    def fields(self, file, span, wrapper):
        start, end = file.resolve(span)
        if file.text(start) != "{" or file.match[start] != end - 1:
            if file.string(span) is not None or file.number(span) is not None:
                self.report(file, span[0], "error", "custom-field-key", "custom fields must be a table")
            return
        entries = file.split(start, (",", ";"))
        if len(entries) > 3:
            self.report(file, start, "error", "custom-field-key",
                        f"{len(entries)} custom fields given, but the maximum is 3")
        for entry in entries:
            first, value = entry[0], entry
            key = None
            if file.text(first) == "[" and file.text(file.match[first] + 1) == "=":
                key = (first + 1, file.match[first])
                value = (file.match[first] + 2, entry[1])
                key_text = file.string(key) or file.source(file.resolve(key))
            elif file.is_name(first) and file.text(first + 1) == "=":
                key, key_text = (first, first + 1), file.text(first)
                value = (first + 2, entry[1])
            if key is None:
                if not wrapper:
                    self.report(file, first, "error", "custom-field-key",
                                "this custom field has no key; use "
                                "[Enum.AnalyticsCustomFieldKeys.CustomField01.Name] = ...")
            else:
                self.field_key(file, key, key_text, wrapper)
            self.field_value(file, value, wrapper)

    def field_key(self, file, key, text, wrapper):
        if re.match(r"^(Enum\.AnalyticsCustomFieldKeys\.CustomField0[123]\.Name)$", text):
            return
        if re.match(r"^CustomField0[123]$", text):
            if not wrapper:
                self.report(file, key[0], "warning", "custom-field-key",
                            f'custom field key "{text}" is typed by hand; the docs only support '
                            f"[Enum.AnalyticsCustomFieldKeys.{text}.Name] and say other keys are ignored")
            return
        if wrapper and text in ("1", "2", "3"):
            return
        if re.match(r"^Enum\.AnalyticsCustomFieldKeys\.CustomField0[123]$", text):
            message = f"add .Name to the key: [{text}.Name]"
        elif (file.string(key) is not None or file.tokens[key[0]].kind == "number"
              or text.startswith("Enum.") or file.text(key[1]) == "="):
            message = (f'custom field key "{text}" is ignored; use '
                       "Enum.AnalyticsCustomFieldKeys.CustomField01.Name (01 to 03)")
        else:
            return  # a variable we cannot read
        self.report(file, key[0], "error", "custom-field-key", message)

    def field_value(self, file, span, wrapper):
        if wrapper:  # the wrapper converts numbers and booleans itself
            return
        resolved = file.resolve(span)
        if file.number(span) is not None or file.source(resolved) in ("true", "false"):
            self.report(file, span[0], "error", "custom-field-value",
                        "custom field values must be strings; use tostring(...)")
            return
        operators = {t.text for t in file.top_level(resolved) if t.kind in ("op", "name")}
        if operators & {"..", "and", "or", "if"}:
            return
        if operators & (ARITHMETIC | COMPARISON | {"not", "#"}):
            self.report(file, span[0], "warning", "custom-field-value",
                        "this custom field value looks like a number or boolean; use tostring(...)")

    def client_values(self, file, params, remotes):
        for param in ("event", "funnel", "currency", "amount", "balance", "value"):
            span = params.get(param)
            if not span or span[1] - span[0] != 1 or not file.is_name(span[0]):
                continue
            name = file.text(span[0])
            for start, end, names in remotes:
                # Any earlier use may be validation, so only flag values never looked at.
                if start < span[0] < end and name in names and not any(
                        file.text(k) == name for k in range(start, span[0])):
                    self.report(file, span[0], "warning", "client-value",
                                f'"{name}" comes straight from the client; exploiters can send anything, '
                                "so validate it or work it out on the server")

    # -- whole project ------------------------------------------------------

    def finish(self):
        def add(level, rule, message):
            self.findings.append(Finding("(project)", 0, 0, level, rule, message))

        events, currencies = len(self.names["event"]), len(self.names["currency"])
        funnels = len(self.names["funnel"]) + (1 if self.onboarding else 0)
        if events > MAX_EVENTS:
            add("error", "too-many-names", f"{events} custom event names; the limit is {MAX_EVENTS}")
        elif events > MAX_EVENTS * 0.8:
            add("warning", "too-many-names", f"{events} custom event names, close to the limit of {MAX_EVENTS}")
        if funnels > MAX_FUNNELS:
            add("error", "too-many-names",
                f"{funnels} funnels (including onboarding); the limit is {MAX_FUNNELS}")
        if currencies > CURRENCIES_MAX:
            add("error", "too-many-names", f"{currencies} currencies; the limit is at most {CURRENCIES_MAX}")
        elif currencies > CURRENCIES_SAFE:
            add("warning", "too-many-names",
                f"{currencies} currencies; Roblox's docs give the limit as {CURRENCIES_SAFE} in two places "
                f"and {CURRENCIES_MAX} in another")
        for param, limit, label in (("transaction", MAX_TRANSACTION_TYPES, "transaction types"),
                                    ("sku", MAX_SKUS, "item SKUs")):
            if len(self.names[param]) > limit:
                add("warning", "too-many-names",
                    f'{len(self.names[param])} {label}; after {limit} Roblox groups them as "Other"')

        for param in ("event", "funnel", "currency"):
            seen = {}
            for name, where in self.names[param].items():
                other = seen.setdefault(re.sub(r"[\s_-]", "", name).lower(), (name, where))
                if other[0] != name:
                    add("warning", "similar-names",
                        f'"{name}" ({where}) and "{other[0]}" ({other[1]}) look like the same '
                        f"{NAME_PARAMS[param]} spelled two ways")
        for funnel, steps in self.steps.items():
            if 1 not in steps and funnel not in self.open_funnels:
                _, _, file, index = steps[min(steps)]
                label = "the onboarding funnel" if funnel is None else f'funnel "{funnel}"'
                self.report(file, index, "warning", "funnel-step",
                            f"{label} never logs step 1, but funnels start at step 1")
        self.findings.sort(key=lambda f: (f.path == "(project)", f.path, f.line, f.col))


# --------------------------------------------------------------------------
# Files and output

def client_side(path):
    """'file' = certainly a client script, 'folder' = probably, None = no sign of it."""
    parts = re.split(r"[\\/]", path)
    stem = re.sub(r"\.luau?$", "", parts[-1], flags=re.I).lower()
    if stem.endswith(".client") or stem.startswith("localscript"):
        return "file"
    if stem.endswith(".server"):
        return None
    if any(part.lower() in CLIENT_DIRS for part in parts[:-1]):
        return "folder"
    return None


def find_files(root):
    if os.path.isfile(root):
        yield root, os.path.basename(root)
        return
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS)
        for name in sorted(names):
            if name.lower().endswith((".lua", ".luau")):
                full = os.path.join(folder, name)
                yield full, os.path.relpath(full, root)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check Roblox AnalyticsService calls in Lua/Luau files.")
    parser.add_argument("paths", nargs="+", help="folder or file to check")
    args = parser.parse_args(argv)

    checker, count = Checker(), 0
    for root in args.paths:
        if not os.path.exists(root):
            print(f"No such file or folder: {root}", file=sys.stderr)
            return 2
        for full, shown in find_files(root):
            try:
                with open(full, encoding="utf-8-sig", errors="replace") as handle:
                    src = handle.read()
            except OSError as err:
                print(f"Cannot read {full}: {err}", file=sys.stderr)
                return 2
            count += 1
            checker.check_source(shown, src)
    if not count:
        print("No .lua or .luau files found, so nothing was checked.", file=sys.stderr)
        return 2
    checker.finish()

    for item in checker.findings:
        place = item.path if item.path == "(project)" else f"{item.path}:{item.line}:{item.col}"
        print(f"{place}: {item.level} [{item.rule}] {item.message}")
    errors = sum(item.level == "error" for item in checker.findings)
    names = checker.names
    print(f"\n{count} files, {checker.calls} analytics calls: {errors} errors, "
          f"{len(checker.findings) - errors} warnings.")
    print(f"Names found: {len(names['event'])} custom events, "
          f"{len(names['funnel']) + bool(checker.onboarding)} funnels, {len(names['currency'])} currencies.")
    if checker.unresolved:
        print(f"{checker.unresolved} names come from variables this checker cannot follow; check those by hand.")
    if not checker.calls and not errors:
        print("\nWARNING: no analytics calls were found, so nothing was checked. This is not a pass. "
              "Check that the path is the game's source folder and that analytics has been added.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
