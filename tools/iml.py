"""Small evaluator for the subset of Make's formula language (IML) used in the blueprints,
plus a simulator that runs a blueprint against a fake data store.

Used by test_logic.py (Scenario A) and test_admin.py (Scenario C). It checks the blueprints'
LOGIC; it cannot prove that Make parses every expression identically.
"""
import json
import re
from datetime import datetime

NOW = "2026-12-17T12:00:00.000Z"

# ----------------------------------------------------------------------------- evaluator
class Tok:
    def __init__(self, kind, val):
        self.kind, self.val = kind, val

    def __repr__(self):
        return f"{self.kind}:{self.val!r}"


def tokenize(s):
    toks, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c.isspace():
            i += 1
        elif c == '"':
            j = s.index('"', i + 1)
            toks.append(Tok("str", s[i + 1:j]))
            i = j + 1
        elif c == "/" and (not toks or toks[-1].kind == "punc" and toks[-1].val in "(;"):
            j = i + 1
            while s[j] != "/":
                j += 2 if s[j] == "\\" else 1
            k = j + 1
            while k < n and s[k].isalpha():
                k += 1
            toks.append(Tok("rx", (s[i + 1:j], s[j + 1:k])))
            i = k
        elif c.isdigit():
            m = re.match(r"\d+(?:\.[A-Za-z_]\w*(?:\[\d+\])*)+", s[i:])
            if m:
                toks.append(Tok("path", m.group(0)))
            else:
                m = re.match(r"\d+(?:\.\d+)?", s[i:])
                toks.append(Tok("num", float(m.group(0))))
            i += len(m.group(0))
        elif c.isalpha() or c == "_":
            m = re.match(r"[A-Za-z_]\w*", s[i:])
            toks.append(Tok("id", m.group(0)))
            i += len(m.group(0))
        elif s.startswith("!=", i):
            toks.append(Tok("op", "!="))
            i += 2
        elif c in "=<>+-":
            toks.append(Tok("op", c))
            i += 1
        elif c in "();":
            toks.append(Tok("punc", c))
            i += 1
        else:
            raise SyntaxError(f"unexpected {c!r} in {s[:60]}")
    return toks


class Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def take(self, kind=None, val=None):
        tok = self.peek()
        if tok is None or (kind and tok.kind != kind) or (val and tok.val != val):
            raise SyntaxError(f"expected {kind} {val}, got {tok}")
        self.i += 1
        return tok

    def expr(self):
        left = self.add()
        tok = self.peek()
        if tok and tok.kind == "op" and tok.val in ("=", "!=", "<", ">"):
            self.i += 1
            return ("cmp", tok.val, left, self.add())
        return left

    def add(self):
        node = self.primary()
        while self.peek() and self.peek().kind == "op" and self.peek().val in "+-":
            op = self.take().val
            node = ("arith", op, node, self.primary())
        return node

    def primary(self):
        tok = self.take()
        if tok.kind in ("str", "num", "rx", "path"):
            return (tok.kind, tok.val)
        if tok.kind == "id":
            if self.peek() and self.peek().val == "(":
                self.take("punc", "(")
                args = [self.expr()]
                while self.peek().val == ";":
                    self.take()
                    args.append(self.expr())
                self.take("punc", ")")
                return ("call", tok.val, args)
            return ("kw", tok.val)
        if tok.val == "(":
            node = self.expr()
            self.take("punc", ")")
            return node
        raise SyntaxError(f"unexpected token {tok}")


def lookup(ctx, path):
    parts = path.split(".")
    cur = ctx.get(parts[0])
    for p in parts[1:]:
        name, *idx = re.split(r"[\[\]]+", p.rstrip("]"))
        if not isinstance(cur, dict):
            return None
        cur = cur.get(name)
        for n in idx:  # Make arrays are 1-indexed
            if not isinstance(cur, list) or len(cur) < int(n):
                return None
            cur = cur[int(n) - 1]
    return cur


def to_text(v):
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def is_empty(v):
    return v is None or v == ""


def num(v):
    return float(to_text(v) or 0)


def js_regex(pattern, flags, text, repl):
    py_repl = re.sub(r"\$(\d)", r"\\\1", repl)
    return re.sub(pattern, py_repl, text, count=0 if "g" in flags else 1,
                  flags=re.I if "i" in flags else 0)


def ev(node, ctx):
    kind = node[0]
    if kind in ("str", "num"):
        return node[1]
    if kind == "rx":
        return node
    if kind == "path":
        return lookup(ctx, node[1])
    if kind == "kw":
        return {"emptystring": "", "space": " ", "true": True, "false": False, "now": NOW}[node[1]]
    if kind == "arith":
        a, b = num(ev(node[2], ctx)), num(ev(node[3], ctx))
        return a + b if node[1] == "+" else a - b
    if kind == "cmp":
        a, b = ev(node[2], ctx), ev(node[3], ctx)
        if node[1] in "<>":
            return num(a) < num(b) if node[1] == "<" else num(a) > num(b)
        try:
            same = float(to_text(a)) == float(to_text(b))
        except ValueError:
            same = to_text(a) == to_text(b)
        return same if node[1] == "=" else not same
    if kind == "call":
        name, args = node[1], node[2]
        if name == "if":
            return ev(args[1], ctx) if ev(args[0], ctx) is True else ev(args[2], ctx)
        vals = [ev(a, ctx) for a in args]
        if name == "ifempty":
            return vals[1] if is_empty(vals[0]) else vals[0]
        if name == "switch":
            subject, rest = to_text(vals[0]), vals[1:]
            for k in range(0, len(rest) - 1, 2):
                if to_text(rest[k]) == subject:
                    return rest[k + 1]
            return rest[-1] if len(rest) % 2 else None
        if name == "replace":
            text, search, repl = to_text(vals[0]), vals[1], to_text(vals[2])
            if isinstance(search, tuple):
                return js_regex(search[1][0], search[1][1], text, repl)
            return text.replace(to_text(search), repl)
        if name == "length":
            if isinstance(vals[0], list):
                return len(vals[0])
            return 0 if vals[0] is None else len(to_text(vals[0]))
        if name == "toString":
            return to_text(vals[0])
        if name == "split":
            return to_text(vals[0]).split(to_text(vals[1]))
        if name == "first":
            return vals[0][0] if isinstance(vals[0], list) and vals[0] else None
        if name == "substring":
            t = to_text(vals[0])
            return t[int(num(vals[1])):int(num(vals[2]))]
        if name == "contains":
            return to_text(vals[1]) in to_text(vals[0])
        if name == "lower":
            return to_text(vals[0]).lower()
        if name == "trim":
            return to_text(vals[0]).strip()
        if name == "formatDate":
            return format_date(*vals)
        if name == "max":
            return max(num(v) for v in vals)
        raise NameError(name)
    raise ValueError(kind)


def render(template, ctx):
    """Render a mapper value. A field that is exactly one {{expr}} keeps its type."""
    if not isinstance(template, str):
        return template
    m = re.fullmatch(r"\{\{(.*?)\}\}", template, flags=re.S)
    if m and "}}" not in m.group(1):
        return ev(Parser(tokenize(m.group(1))).expr(), ctx)
    return re.sub(r"\{\{(.*?)\}\}", lambda m: to_text(ev(Parser(tokenize(m.group(1))).expr(), ctx)),
                  template, flags=re.S)


def check_condition(c, ctx):
    a = to_text(render(c["a"], ctx))
    b = to_text(render(c.get("b", ""), ctx))
    return {
        "exist": lambda: a != "", "notexist": lambda: a == "",
        "text:equal": lambda: a == b, "text:notequal": lambda: a != b,
        "text:startwith": lambda: a.startswith(b), "text:notstartwith": lambda: not a.startswith(b),
        "number:greater": lambda: float(a or 0) > float(b or 0),
    }[c["o"]]()


def passes(module, ctx):
    f = module.get("filter")
    return not f or any(all(check_condition(c, ctx) for c in group) for group in f["conditions"])




def format_date(value, fmt, tz=None):
    if not value:
        return ""
    d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    for a, b in (("YYYY", "%Y"), ("MM", "%m"), ("DD", "%d"), ("HH", "%H"), ("mm", "%M")):
        fmt = fmt.replace(a, b)
    return d.strftime(fmt)


def search_matches(record, ds_filter):
    """Data store 'Search records' filter: 'a' is a field name."""
    def ok(c):
        v = to_text(record.get(c["a"]))
        return {"text:equal": v == c.get("b", ""), "boolean:equal": v == to_text(c.get("b"))}[c["o"]]
    return any(all(ok(c) for c in group) for group in ds_filter)


class Sim:
    """Runs a blueprint flow. Router semantics as in Make: every route whose filter passes runs, in order."""

    def __init__(self, blueprint, store, ai=None, search_shape="nested", fail_models=()):
        self.bp, self.store, self.ai, self.shape = blueprint, store, ai, search_shape
        self.fail_models = set(fail_models)  # Gemini models that answer with an error (e.g. 503)
        self.ran, self.sent, self.writes, self.breaks = [], [], [], []

    def run(self, update):
        ctx = {"1": update}
        self.ctx = ctx
        self._flow(self.bp["flow"][1:], ctx)
        return self

    def _flow(self, flow, ctx):
        i = 0
        while i < len(flow):
            m = flow[i]
            if not passes(m, ctx):
                return
            mod, mid = m["module"], str(m["id"])
            if mod == "builtin:BasicRouter":
                for r in m["routes"]:
                    self._flow(r["flow"], ctx)
                return
            self.ran.append(m["id"])
            mp = m.get("mapper") or {}
            # Make refuses these modules at run time when a required field is missing.
            required = {"datastore:GetRecord": ("key", "returnWrapped"),
                        "datastore:UpdateRecord": ("key", "upsert", "overwriteArrays"),
                        "datastore:AddRecord": ("overwrite",)}.get(mod, ())
            missing = [f for f in required if f not in mp]
            assert not missing, f"module {m['id']} ({mod}) lacks required field(s) {missing}"
            if mod == "datastore:GetRecord":
                ctx[mid] = dict(self.store.get(to_text(render(mp["key"], ctx)), {}))
            elif mod in ("datastore:AddRecord", "datastore:UpdateRecord"):
                key = to_text(render(mp["key"], ctx))
                data = {k: render(v, ctx) for k, v in mp["data"].items()}
                self.writes.append((m["id"], key, data))
                self.store[key] = data
            elif mod == "datastore:SearchRecord":
                hits = [(k, r) for k, r in self.store.items() if search_matches(r, mp["filter"])][: int(m["parameters"]["limit"])]
                bundles = [({"key": k, "data": r} if self.shape == "nested" else dict(r, key=k)) for k, r in hits]
                agg = flow[i + 1]
                assert agg["module"] == "util:TextAggregator" and agg["parameters"]["feeder"] == m["id"]
                rows = []
                for b in bundles:
                    ctx[mid] = b
                    rows.append(to_text(render(agg["mapper"]["value"], ctx)))
                ctx.pop(mid, None)
                ctx[str(agg["id"])] = {"text": agg["parameters"]["rowSeparator"].join(rows)}
                self.ran.append(agg["id"])
                i += 1
            elif mod == "gemini-ai:createACompletionGeminiPro" and mp["model"] in self.fail_models:
                self._flow(m.get("onerror") or [], ctx)  # error route; the main flow stops here
                return
            elif mod == "gemini-ai:createACompletionGeminiPro":
                ctx[mid] = {"candidates": [{"content": {"role": "model", "parts": [
                    {"text": json.dumps(self.ai, ensure_ascii=False)}]}, "finishReason": "STOP"}]}
            elif mod == "json:ParseJSON":
                ctx[mid] = json.loads(to_text(render(mp["json"], ctx)))
            elif mod == "telegram:SendReplyMessage":
                self.sent.append({"id": m["id"], "conn": m["parameters"]["__IMTCONN__"],
                                  "chat": to_text(render(mp["chatId"], ctx)),
                                  "text": to_text(render(mp["text"], ctx))})
            elif mod == "builtin:Ignore":
                return
            elif mod == "builtin:Break":  # Make stores the run and retries it later
                self.breaks.append(m["id"])
                return
            else:
                raise NotImplementedError(mod)
            i += 1

    def text_of(self, mid):
        return next(s["text"] for s in self.sent if s["id"] == mid)
