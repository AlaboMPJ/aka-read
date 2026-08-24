#!/usr/bin/env python3
"""aka-read - read Claude Code conversations the way you read notes, not the way a terminal shows them.

THE PROBLEM THIS SOLVES, in the operator's words: he needs something five pages back and the
terminal makes him scroll for it, which stops him working. A transcript is not a stream, it is a
DOCUMENT with a structure the terminal throws away: his own prompts are the spine, the assistant's
text is the body, and the tool calls are apparatus that should be folded shut until wanted.

WHY IT READS THE JSONL DIRECTLY. Claude Code already writes every session to
~/.claude/projects/<slug>/<uuid>.jsonl. Nothing needs exporting, nothing needs syncing, and a
session being read here is the same bytes the CLI is appending to. Local to local.

    aka-read              serve on 4477 and print the URL
    aka-read --port 5500

ACTIONING WHILE READING: any turn can be queued. The queue is a plain file at
~/.claude/aka-read-queue.md, so `cat` it into a prompt, or read it from a hook, and the thing you
found on page five becomes the next instruction without retyping it.
"""
import http.server, socketserver, os, json, glob, re, urllib.parse, html, argparse
import collections, datetime

ROOT = os.path.expanduser("~/.claude/projects")
QUEUE = os.path.expanduser("~/.claude/aka-read-queue.md")
HERE = os.path.dirname(os.path.abspath(__file__))


_VOCAB = None
_RX = {}


def _vocab():
    """The subjects to count are HIS, not a generic keyword list.

    Taken from the office ids in roles.json, the meme grammars and world names, plus the project
    words that actually recur here. A generic topic model would return "the", "model" and "file";
    counting his own canon returns things he can act on.
    """
    global _VOCAB
    if _VOCAB is not None:
        return _VOCAB
    v = set()
    try:
        r = json.load(open("/home/sphinxy/register/roles.json", encoding="utf-8"))
        v |= {o["id"].replace("_", " ") for o in r.get("offices", []) if o.get("id")}
    except Exception:
        pass
    try:
        g = json.load(open("/home/sphinxy/brandforge/meme_grammar.json", encoding="utf-8"))
        v |= {x["name"].lower() for x in g.get("grammars", []) if x.get("name")}
    except Exception:
        pass
    v |= {"register", "meme", "cipher", "book", "plate", "lora", "licence", "canela", "sohne",
          "gentium", "datum", "typeface", "font", "ikenga", "mbari", "bourse", "slayt", "ibis",
          "ai-8o", "training", "corpus", "comfyui", "nuke", "blender", "phd", "csm", "rca",
          "goldsmiths", "course", "pedagogy", "outreach", "email", "provenance", "taste",
          "prefigurative", "purple team", "stress test", "harbourmaster", "alabo", "uli",
          "nsibidi", "brackish", "diaspore", "classification", "billboard", "grammar", "world",
          "provenance", "zenodo", "doi", "handoff", "skill", "gate", "audit"}
    _VOCAB = sorted(x for x in v if len(x) >= 4 or x in ("uli", "phd"))
    global _RX
    _RX = {x: re.compile(r"(?<![a-z0-9])" + re.escape(x) + r"(?![a-z0-9])") for x in _VOCAB}
    return _VOCAB


_KNOWN = None


def _known():
    """Everything already written down: AGENTS.md, the memory files, the handoffs.

    THIS IS THE ONE THAT MATTERS. The expensive failure is not a session that built nothing; it is
    a session that spent hours RE-DERIVING something already recorded, because the record existed
    and nothing retrieved it. That is a retrieval failure wearing research clothes, and it is
    invisible unless you check the transcript against the corpus.
    """
    global _KNOWN
    if _KNOWN is not None:
        return _KNOWN
    txt = []
    for pat in ("/home/sphinxy/AGENTS.md",
                "/home/sphinxy/.claude/projects/-home-sphinxy/memory/*.md",
                "/home/sphinxy/_handoff/*.md"):
        for f in glob.glob(pat):
            try:
                txt.append(open(f, encoding="utf-8", errors="ignore").read().lower())
            except Exception:
                pass
    _KNOWN = " ".join(txt)
    return _KNOWN


# QUERIES THAT MUST NOT LEAVE THIS MACHINE.
#
# The re-derivation list is quoted web-search queries, and a search history is one of the most
# revealing things a person owns. On his own screen that is fine, it is his. But this server now
# has a SKILL pointed at it, so the same JSON can be pulled into a foreign API context by an
# assistant doing pattern work. The first run of that list surfaced a medical query. That is
# nobody's business but the owner's, and it belongs in no panel, no report and no prompt.
#
# So the filter lives at the SERVER, never in the UI. A rule that must be remembered by the caller
# is not a control: if it is redacted only when drawn, the next caller gets it raw.
_PRIVATE = re.compile(
    r"\b(autis\w*|adhd|assessment waiting|diagnos\w*|therap\w*|counsell?\w*|nhs|gp |clinic|"
    r"fertility|sperm|ivf|conceiv\w*|pregnan\w*|hiv|prep |std|sti |sexual\w*|gender|trans\w*|"
    r"queer|celiba\w*|dating|depress\w*|anxiet\w*|mental health|medication|prescri\w*|"
    r"visa|immigration|indefinite leave|asylum|deport\w*|"
    r"debt|overdraft|bailiff|arrears|credit score|bankrupt\w*|benefits|universal credit)\b",
    re.I)


def _safe_q(q):
    """True when a quoted query is safe to hand to anything but his own screen."""
    return not _PRIVATE.search(q or "")


_PORT = 4477
_ANA_CACHE = os.path.expanduser("~/.cache/aka-read-analyse.json")


def _akey():
    ss = sessions()
    return "%d:%d:%d" % (len(ss), int(max((x["mtime"] for x in ss), default=0)),
                         sum(x.get("bytes", 0) for x in ss[:8]))


try:
    _c = json.load(open(_ANA_CACHE, encoding="utf-8"))
    _ANA = (_c["k"], _c["p"])
except Exception:
    _ANA = None

_NAMES_CACHE = os.path.expanduser("~/.cache/aka-read-names.json")
try:
    _NAMES = json.load(open(_NAMES_CACHE, encoding="utf-8"))
except Exception:
    _NAMES = {}


def _save_names():
    try:
        os.makedirs(os.path.dirname(_NAMES_CACHE), exist_ok=True)
        json.dump(_NAMES, open(_NAMES_CACHE, "w", encoding="utf-8"))
    except Exception:
        pass


_ORPH = None
_ORPH_CACHE = os.path.expanduser("~/.cache/aka-read-orphans.json")


# EVERYTHING HE HAS EVER TYPED, not only what the live directory still holds.
#
# THE BLINDSPOT THIS CLOSES, found 2026-08-24 by failing to answer a question he was sure he had
# asked here. He was right and the tool was wrong: the live transcript directory holds 83 files
# going back only to 27 July, because an earlier version of Claude Code archived the rest. On this
# disk there are ALSO 3,416 transcripts under projects_old_2026-04-17_063603 and 43,508 prompt
# lines in ~/.claude/history.jsonl going back to 2025. Reading one directory and calling it the
# archive is how a search says "you never asked that" about something he plainly did ask.
#
# history.jsonl is the cheapest and deepest of the three: one line per prompt, no assistant text,
# no tool calls, so it is small enough to scan on every query and it reaches furthest back.
HIST = os.path.expanduser("~/.claude/history.jsonl")
OLDP = os.path.expanduser("~/.claude/projects_old_2026-04-17_063603")


def hist_search(needle, limit=60):
    """His own prompts, all the way back, from the prompt history file."""
    n, out, seen = needle.lower(), [], set()
    try:
        fh = open(HIST, encoding="utf-8", errors="ignore")
    except Exception:
        return out
    with fh:
        for line in fh:
            if n not in line.lower():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            d = r.get("display") or r.get("text") or r.get("prompt") or ""
            if not isinstance(d, str) or n not in d.lower():
                continue
            d = " ".join(d.split())
            k = d[:80].lower()
            if k in seen:
                continue
            seen.add(k)
            i = d.lower().index(n)
            out.append({"where": "prompt history", "ts": r.get("timestamp", 0),
                        "project": r.get("project", ""), "session": r.get("sessionId", ""),
                        "snippet": d[max(0, i - 120):i + 260]})
    out.sort(key=lambda x: -(x["ts"] or 0))
    return out[:limit]


def old_search(needle, limit=40):
    """The archived transcripts. Scanned raw, because 3,416 files is too many to parse."""
    n, out = needle.lower(), []
    d = os.path.join(OLDP, "-home-sphinxy")
    if not os.path.isdir(d):
        return out
    fs = sorted((os.path.join(d, f) for f in os.listdir(d) if f.endswith(".jsonl")),
                key=lambda f: -os.path.getmtime(f))
    for fp in fs:
        if len(out) >= limit:
            break
        try:
            raw = open(fp, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        low = raw.lower()
        if n not in low:
            continue
        i = low.index(n)
        out.append({"where": "archived transcript", "ts": os.path.getmtime(fp) * 1000,
                    "session": os.path.basename(fp)[:-6],
                    "snippet": " ".join(raw[max(0, i - 200):i + 320].split())[:420]})
    return out


_ASKS = None
_ASKS_CACHE = os.path.expanduser("~/.cache/aka-read-unanswered.json")

_ASK_STOP = set("""the and for with what how does from that this are was were when which who why
into about can has have you your not but its it's should would could there here they them then
than also just like some more most very much need needs want wants make makes get got give gives
also our out off over under all any one two now new say said see saw look looks think thought
thing things stuff yet even still same other another every each been being have had did do done
lets let us we me my mine i'm im ive i've dont don't doesn't isn't ie eg etc""".split())


def _unanswered():
    """Questions he asked that the session never came back to.

    THIS IS THE ONE HE KEEPS ASKING FOR. A question goes in mid-turn, twenty tool calls carry the
    session somewhere else, and it is never answered. Nobody notices, because the transcript
    scrolls past and the next prompt looks like the conversation moved on by agreement.

    THE TEST IS NOT SENTIMENT, IT IS RECURRENCE. Take the distinctive words of the question, then
    look at every assistant word that came AFTER it in the same session. If the subject of the
    question barely reappears, the question was not answered. That is checkable, it needs no
    judgement about quality, and it fails in the right direction: a question answered badly still
    counts as answered here, which is the conservative way round.
    """
    ss = sessions()[:60]
    stamp = "%d:%d" % (len(ss), int(max((x["mtime"] for x in ss), default=0)))
    try:
        c = json.load(open(_ASKS_CACHE, encoding="utf-8"))
        if c.get("stamp") == stamp:
            return c["rows"]
    except Exception:
        pass
    rows = []
    for sess in ss:
        try:
            ts = turns(sess["path"])
        except Exception:
            continue
        for i, t in enumerate(ts):
            if not t["prompt"] or "?" not in t["text"]:
                continue
            txt = " ".join(t["text"].split())
            if len(txt) < 18 or len(txt) > 420:
                continue
            terms = {w for w in re.findall(r"[a-z][a-z0-9'-]{3,}", txt.lower())
                     if w not in _ASK_STOP}
            if len(terms) < 3:
                continue
            after = " ".join(x["text"].lower() for x in ts[i + 1:]
                             if x["text"] and not x["prompt"])
            if not after:
                covered = 0.0
            else:
                covered = sum(1 for w in terms if w in after) / float(len(terms))
            if covered < 0.5:
                rows.append({"session": sess["id"], "n": t["n"], "mtime": sess["mtime"],
                             "text": txt[:340], "covered": round(covered, 2),
                             "terms": sorted(terms)[:8],
                             "tail": i > len(ts) - 12})
    # THE LAST ASK OF A SESSION IS THE ONE MOST LIKELY TO HAVE BEEN LOST, so it sorts first, then
    # by how little of it came back, then by recency.
    rows.sort(key=lambda r: (not r["tail"], r["covered"], -r["mtime"]))
    rows = [r for r in rows if _safe_q(r["text"])][:120]
    try:
        os.makedirs(os.path.dirname(_ASKS_CACHE), exist_ok=True)
        json.dump({"stamp": stamp, "rows": rows}, open(_ASKS_CACHE, "w", encoding="utf-8"))
    except Exception:
        pass
    return rows


def _warm():
    """Everything expensive, computed once at start-up in a thread.

    The cold rebuild of the pattern layer is eighty seconds. If that happens when he clicks
    Overview, he sees the word "Counting" and closes the tab, which is exactly what happened. It
    happens here instead, while he is reading, and the panel is instant whenever he reaches it.
    """
    global _ORPH, _ASKS
    try:
        if not _ANA or _ANA[0] != _akey():
            import urllib.request as _u
            _u.urlopen("http://127.0.0.1:%d/api/analyse" % _PORT, timeout=600).read()
    except Exception:
        pass
    try:
        _ORPH = _orphans()
    except Exception:
        _ORPH = []
    try:
        _ASKS = _unanswered()
    except Exception:
        _ASKS = []


def _orphans():
    """Which of the things he built ever got used again.

    CACHED TO DISK, because the honest version of this reads every transcript and that took 115
    seconds the first time. He asked for instant and he is right to: a panel that takes two
    minutes is a panel nobody opens, so the measurement may as well not exist. The cache is keyed
    on the newest transcript's mtime, so it rebuilds exactly when there is something new to see.
    """
    names = {}
    bd = os.path.expanduser("~/.local/bin")
    if os.path.isdir(bd):
        for f in os.listdir(bd):
            if os.path.isfile(os.path.join(bd, f)) and re.match(r"^(ala|aka)", f) \
               and not re.search(r"\.(bak|v\d)", f):
                names[f] = {"name": f, "kind": "tool"}
    sd = os.path.expanduser("~/.claude/skills")
    if os.path.isdir(sd):
        for f in os.listdir(sd):
            if os.path.isfile(os.path.join(sd, f, "SKILL.md")):
                names[f] = {"name": f, "kind": "skill"}
    if not names:
        return []
    ss = sessions()[:120]
    stamp = "%d:%d" % (len(names), int(max((x["mtime"] for x in ss), default=0)))
    try:
        c = json.load(open(_ORPH_CACHE, encoding="utf-8"))
        if c.get("stamp") == stamp:
            return c["rows"]
    except Exception:
        pass
    # A REGEX ALTERNATION OF 143 NAMES, run with findall across hundreds of megabytes, took over
    # two minutes and blocked the whole server, because findall scans every byte and allocates a
    # match for each hit. The question is only WHETHER a name appears, so a substring test is the
    # right instrument: it is C-level and it stops at the first occurrence.
    keys = list(names)
    hits = {n: [] for n in names}
    for sess in sorted(ss, key=lambda x: x["mtime"]):
        try:
            raw = open(sess["path"], encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        m_ = sess["mtime"]
        for n in keys:
            if names[n]["kind"] == "skill":
                # A SKILL NAME APPEARS IN EVERY SESSION WHETHER OR NOT IT RAN, because the
                # available-skills listing is in the prompt. Counting that as use reported all 68
                # skills healthy, which is a false green of exactly the kind rule 20 warns about:
                # a check that cannot fail in the direction that matters is not a check. Require
                # the INVOCATION form instead, which only appears when it was actually called.
                if ('"skill": "%s"' % n) in raw or ('<command-name>/%s' % n) in raw \
                   or ("skills/%s/SKILL.md" % n) in raw:
                    hits[n].append(m_)
            elif n in raw:
                hits[n].append(m_)
    rows = []
    for n, meta in names.items():
        h = hits[n]
        # BORN IS THE FIRST SESSION THAT NAMED IT. Anything after that is a later use. A thing
        # mentioned in exactly one session was written and never returned to, whatever its
        # file dates say.
        rows.append({"name": n, "kind": meta["kind"],
                     "born": h[0] if h else 0, "last": h[-1] if h else 0,
                     "sessions": len(h), "used": max(0, len(h) - 1)})
    rows.sort(key=lambda x: (x["used"], -x["born"]))
    try:
        os.makedirs(os.path.dirname(_ORPH_CACHE), exist_ok=True)
        json.dump({"stamp": stamp, "rows": rows}, open(_ORPH_CACHE, "w", encoding="utf-8"))
    except Exception:
        pass
    return rows


def name_session(ts, path):
    """A name derived from the transcript, never invented.

    NOT "biggest breakthrough": that needs judgement a heuristic cannot do, and it is
    optimism-biased, because most sessions have no breakthrough and naming them as though they did
    makes the list useless. What IS derivable and honest: the date, what the session was actually
    ABOUT by the operator's own vocabulary, how much was WRITTEN, and how much of the research was
    already on disk.
    """
    prompts = [t for t in ts if t["prompt"]]
    if not prompts:
        return {"title": "no prompts", "subjects": [], "wrote": 0, "searched": 0, "rederived": []}
    blob = " ".join(t["text"].lower() for t in prompts)
    counts = [(v, len(_RX[v].findall(blob))) for v in _vocab()]
    subs = [v for v, n in sorted(counts, key=lambda x: -x[1]) if n > 1][:3]
    wrote = searched = 0
    for t in ts:
        for tool in t["tools"]:
            if tool["kind"] != "call":
                continue
            nm = tool["name"]
            if nm in ("Write", "Edit", "NotebookEdit"):
                wrote += 1
            elif nm == "Bash":
                # MOST WRITES IN THIS HOUSE GO THROUGH BASH. Counting only Write and Edit reported
                # wrote=0 for a session that produced a skill, two applications and four outreach
                # letters, which would have made the "researched and shipped nothing" row false.
                # A number that is only counted one way is a number that is wrong the other way.
                wrote += len(re.findall(r"(?:cat >|tee)\s+[~/][\w./-]+", tool["body"]))
            elif nm in ("WebSearch", "WebFetch"):
                searched += 1
    # WHAT WAS LOOKED UP THAT WAS ALREADY WRITTEN DOWN.
    #
    # THE FIRST VERSION OF THIS WAS USELESS and it is worth saying why, because it is the third
    # time today the same shape of error appeared. It asked "does the corpus mention this
    # subject", and AGENTS.md mentions every subject, so it fired on eight rows of fourteen. A
    # signal that fires on most rows carries no information.
    #
    # The precise question is not about subjects. It is: DID A WEB SEARCH GO OUT FOR SOMETHING
    # WHOSE ANSWER IS ALREADY ON DISK. So compare the actual QUERY STRINGS against the corpus, and
    # require a real overlap of distinctive terms rather than a single common word.
    rederived = []
    if searched:
        k = _known()
        stop = {"the", "and", "for", "with", "what", "how", "does", "from", "that", "this",
                "are", "was", "were", "when", "which", "who", "why", "into", "about", "uk",
                "2026", "2025", "best", "new", "not", "you", "your", "can", "has", "have"}
        for t in ts:
            for tool in t["tools"]:
                if tool["kind"] != "call" or tool["name"] not in ("WebSearch", "WebFetch"):
                    continue
                try:
                    q_ = json.loads(tool["body"]).get("query") or json.loads(tool["body"]).get("prompt") or ""
                except Exception:
                    q_ = tool["body"]
                terms = [w for w in re.findall(r"[a-z][a-z0-9-]{3,}", str(q_).lower())
                         if w not in stop]
                if len(terms) < 3:
                    continue
                hit = [w for w in terms if w in k]
                # every distinctive term already on disk, and at least four of them: that is a
                # question the corpus could have answered
                if len(hit) == len(terms) and len(terms) >= 4:
                    rederived.append(" ".join(terms[:6]))
        rederived = [r for r in sorted(set(rederived)) if _safe_q(r)][:4]
    # A HEX ID IS NOT A NAME. When nothing in his vocabulary recurs, the honest fallback is the
    # first thing he actually typed, trimmed. "unclassified" and an 8-character hash are both ways
    # of saying the tool gave up, and a list of those is unreadable.
    if subs:
        title = " \u00b7 ".join(subs)
    else:
        first = " ".join(prompts[0]["text"].split())
        first = re.sub(r"^(also|and|so|ok|okay|now|then|yes|no)\b[ ,]*", "", first, flags=re.I)
        title = (first[:52] + "\u2026") if len(first) > 52 else (first or "no subject")
    return {"title": title,
            "subjects": subs, "wrote": wrote, "searched": searched,
            "rederived": rederived, "prompts": len(prompts)}


def sessions(slug=None):
    out = []
    for d in sorted(glob.glob(os.path.join(ROOT, "*"))):
        s = os.path.basename(d)
        if slug and s != slug:
            continue
        for f in glob.glob(os.path.join(d, "*.jsonl")):
            st = os.stat(f)
            out.append({"id": os.path.basename(f)[:-6], "slug": s, "path": f,
                        "bytes": st.st_size, "mtime": int(st.st_mtime)})
    out.sort(key=lambda x: -x["mtime"])
    return out


def _text(msg):
    c = (msg or {}).get("content")
    if isinstance(c, str):
        return c, []
    parts, tools = [], []
    for x in (c or []):
        if not isinstance(x, dict):
            continue
        t = x.get("type")
        if t == "text":
            parts.append(x.get("text", ""))
        elif t == "tool_use":
            tools.append({"kind": "call", "name": x.get("name", ""),
                          "body": json.dumps(x.get("input", {}))[:2400]})
        elif t == "tool_result":
            rc = x.get("content")
            body = rc if isinstance(rc, str) else json.dumps(rc)
            tools.append({"kind": "result", "name": "", "body": (body or "")[:2400]})
    return "\n".join(parts), tools


_TURNS = {}


def turns(path):
    """Parse a transcript into turns, memoised on the file's mtime and size.

    THE WHOLE COST OF THE PATTERN LAYER WAS HERE. /api/analyse walks sixty transcripts and every
    caller re-parsed all of them, so the overview took ninety seconds cold and twenty-four warm
    and he watched it say "Counting" instead of showing him anything. A transcript is immutable
    once written, except the live one, which is why the key carries size as well as mtime: the
    session being appended to right now correctly misses the cache and everything else hits it.
    """
    try:
        st = os.stat(path)
        key = (path, int(st.st_mtime), st.st_size)
    except Exception:
        key = None
    if key and key in _TURNS:
        return _TURNS[key]
    out = []
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for i, line in enumerate(fh):
            try:
                r = json.loads(line)
            except Exception:
                continue
            k = r.get("type")
            if k not in ("user", "assistant"):
                continue
            txt, tools = _text(r.get("message"))
            txt = txt.strip()
            # A user row carrying only a tool_result is APPARATUS, not a prompt. Treating those as
            # prompts is what makes a transcript unreadable: the outline fills with machine noise
            # and his actual instructions disappear into it.
            is_prompt = k == "user" and txt and not txt.startswith("<") and "tool_result" not in txt[:40]
            if not txt and not tools:
                continue
            out.append({"n": len(out), "line": i, "role": k, "prompt": bool(is_prompt),
                        "text": txt, "tools": tools, "ts": r.get("timestamp") or ""})
    if key:
        if len(_TURNS) > 90:          # bounded, so a long-lived server does not grow forever
            _TURNS.clear()
        _TURNS[key] = out
    return out


class H(http.server.SimpleHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        try:
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            return self._send(200, open(os.path.join(HERE, "read.html"), "rb").read(),
                              "text/html; charset=utf-8")
        if u.path == "/api/sessions":
            named = q.get("named", ["0"])[0] == "1"
            ss = sessions()[:120]
            if named:
                # NAMING 60 SESSIONS MEANS PARSING 60 TRANSCRIPTS, which took over ninety seconds
                # and timed the nav out entirely. A name only changes when the transcript changes,
                # so it is cached per session on its own mtime and size. First call after a
                # session grows costs one parse; every other call is a dict lookup.
                _vocab()
                for x in ss[:60]:
                    k = "%s:%d:%d" % (x["id"], int(x["mtime"]), x.get("bytes", 0))
                    hit = _NAMES.get(k)
                    if hit is None:
                        try:
                            hit = name_session(turns(x["path"]), x["path"])
                        except Exception:
                            hit = {}
                        _NAMES[k] = hit
                        _save_names()
                    x.update(hit)
            return self._send(200, json.dumps({"sessions": ss}))
        if u.path == "/api/turns":
            sid = q.get("id", [""])[0]
            m = [s for s in sessions() if s["id"] == sid]
            if not m:
                return self._send(404, json.dumps({"error": "no such session"}))
            return self._send(200, json.dumps({"id": sid, "turns": turns(m[0]["path"])}))
        if u.path == "/api/search":
            needle = (q.get("q", [""])[0] or "").lower()
            if len(needle) < 3:
                return self._send(200, json.dumps({"hits": []}))
            hits = []
            for s in sessions()[:40]:
                for t in turns(s["path"]):
                    if needle in t["text"].lower():
                        i = t["text"].lower().index(needle)
                        hits.append({"session": s["id"], "mtime": s["mtime"], "n": t["n"],
                                     "role": t["role"], "prompt": t["prompt"],
                                     "snippet": t["text"][max(0, i - 90): i + 190]})
                        if len(hits) > 300:
                            break
                if len(hits) > 300:
                    break
            return self._send(200, json.dumps({"hits": hits, "q": needle}))
        if u.path == "/api/analyse":
            # THE PATTERN LAYER. Reading a transcript tells you what happened; this tells you what
            # you KEEP doing. Three things a transcript will not show you by scrolling:
            #   LOOPS      a subject you returned to across separate sessions, which is either a
            #              thing that is not finished or a thing that is not decided.
            #   FOCUS      where the hours actually went, by turns rather than by intention.
            #   UNRESOLVED prompts that opened a question and never got a session of their own.
            # It is proprietary in the only sense that matters: it runs on his own transcripts, on
            # his machine, and the vocabulary it counts is HIS, taken from roles.json and the
            # meme grammars rather than from a generic keyword list.
            # CACHED WHOLE, ON DISK. Memoising the parse took this from ninety seconds to eight,
            # and eight is still not instant. The pattern layer only changes when a transcript
            # does, so the answer is kept verbatim and keyed on the newest transcript.
            if _ANA and _ANA[0] == _akey():
                return self._send(200, _ANA[1])
            import math  # collections and datetime are module-level; a function-local
            # import here would shadow them for the WHOLE method, which is exactly what broke
            # /api/digest: a local import binds the name in the enclosing FUNCTION scope, so an
            # earlier branch importing it makes every later branch see an unbound local.
            vocab = _vocab()
            per_session, subject_sessions = [], collections.defaultdict(set)
            word_counts = collections.Counter()
            for s in sessions()[:60]:
                ts = turns(s["path"])
                prompts = [t for t in ts if t["prompt"]]
                if not prompts:
                    continue
                blob = " ".join(t["text"].lower() for t in prompts)
                # WORD BOUNDARIES, NEVER SUBSTRINGS. The first version matched "ual" inside
                # actual, visual, manual and eventual, and "doi" inside doing and avoid, so the
                # top of the loop list was noise. Same fault family as a "registrar" pattern
                # claiming every provenance_registrar frame: a term is a WORD, not a run of
                # characters, and a report built on substrings is confidently wrong.
                subs = sorted({v for v in vocab if _RX[v].search(blob)})
                for v in subs:
                    subject_sessions[v].add(s["id"])
                word_counts.update(subs)
                # USE THE SAME CACHE THE SESSION LIST USES. Calling name_session here parsed
                # every transcript a SECOND time and turned a fast panel into a two-minute stall,
                # which is how the overview came to sit on "Counting" forever. One parse, one
                # cache, every caller.
                k_ = "%s:%d:%d" % (s["id"], int(s["mtime"]), s.get("bytes", 0))
                nm_ = _NAMES.get(k_)
                if nm_ is None:
                    nm_ = name_session(ts, s["path"])
                    _NAMES[k_] = nm_
                nm_ = nm_ or {}
                nm_.setdefault("subjects", []); nm_.setdefault("wrote", 0)
                nm_.setdefault("searched", 0); nm_.setdefault("rederived", [])
                nm_.setdefault("title", "no subject")
                per_session.append({"id": s["id"], "mtime": s["mtime"],
                                    "turns": len(ts), "prompts": len(prompts),
                                    "subjects": subs[:14], "top": nm_["subjects"],
                                    "wrote": nm_["wrote"], "searched": nm_["searched"],
                                    "rederived": nm_["rederived"], "title": nm_["title"],
                                    "opens": sum(1 for t in prompts if t["text"].rstrip().endswith("?"))})
            loops = sorted(((v, len(ids)) for v, ids in subject_sessions.items() if len(ids) > 1),
                           key=lambda x: -x[1])[:24]
            # PAIRS THAT KEEP MEETING. A subject pair appearing in many sessions together is
            # either one thing wearing two names, or a connection not yet built.
            pairs = collections.Counter()
            for ps in per_session:
                ss = ps["subjects"]
                for a_ in range(len(ss)):
                    for b_ in range(a_ + 1, len(ss)):
                        pairs[(ss[a_], ss[b_])] += 1
            edges = [{"a": a_, "b": b_, "n": n} for (a_, b_), n in pairs.most_common(90) if n > 1]
            # THE OVERVIEW. A count is not an insight. An insight is a count plus the thing you
            # would do about it, so every row below carries an ACTION the page can take: search a
            # subject, or open the session where it happened. A row with no action is a fact, and
            # facts belong in the map underneath rather than at the top of the page.
            now = max((p["mtime"] for p in per_session), default=0)
            DAY = 86400.0
            last_seen, wrote_for = {}, collections.Counter()
            for ps in per_session:
                for v in ps["subjects"]:
                    last_seen[v] = max(last_seen.get(v, 0), ps["mtime"])
                    wrote_for[v] += ps["wrote"]
            ins = []

            # DROPPED. Returned to repeatedly, then not touched. Either finished and unrecorded,
            # or abandoned. Both are worth seeing; only you can tell which.
            # AGE ALONE IS NOT A SIGNAL, and the first version of this row proved it by naming
            # slayt as dropped on the strength of 26 sessions and 10 days, while the same row
            # reported 586 writes. That subject was BUILT, hard, and then finished. Age fires on
            # everything, and a signal that fires on everything carries no information: the exact
            # fault the re-derivation row had, caught the same way, by reading its own output.
            #
            # The real question is TALK AGAINST BUILD. A subject returned to across many sessions
            # that produced few files is a thing being discussed instead of made.
            for v, ids in sorted(subject_sessions.items(), key=lambda x: -len(x[1])):
                if len(ids) < 4:
                    continue
                age = (now - last_seen.get(v, now)) / DAY
                per = wrote_for[v] / float(len(ids))
                if age >= 6 and per < 12:
                    ins.append({"kind": "dropped", "head": v,
                                "detail": "%d sessions, %d files written across all of them, "
                                          "last touched %d days ago"
                                          % (len(ids), wrote_for[v], round(age)),
                                "n": len(ids), "sort": len(ids) * 6 + age - per * 2,
                                "act": {"t": "search", "v": v}})
            # NEVER JOINED. Two subjects that keep arriving in the same session and have never
            # been the session's own subject together. A connection not built.
            joined = {tuple(sorted(ps["top"][:2])) for ps in per_session if len(ps["top"]) >= 2}
            for e in edges[:24]:
                if e["n"] >= 6 and tuple(sorted((e["a"], e["b"]))) not in joined:
                    ins.append({"kind": "unjoined", "head": e["a"] + " + " + e["b"],
                                "detail": "met in %d sessions, never worked on together" % e["n"],
                                "n": e["n"], "sort": e["n"] * 3,
                                "act": {"t": "search", "v": e["a"] + " " + e["b"]}})
            # RE-DERIVED. Searched the web for what was already on disk.
            for ps in per_session:
                if ps["rederived"]:
                    ins.append({"kind": "rederived", "head": ps["rederived"][0],
                                "detail": "searched the web, already in AGENTS.md, memory or a handoff",
                                "n": len(ps["rederived"]), "sort": 40 + len(ps["rederived"]) * 4,
                                "act": {"t": "open", "v": ps["id"]}})
            # RESEARCHED AND SHIPPED NOTHING. Not automatically bad. Worth counting.
            for ps in per_session:
                if ps["searched"] >= 12 and ps["wrote"] == 0:
                    ins.append({"kind": "notbuilt", "head": ps["title"],
                                "detail": "%d web searches, nothing written" % ps["searched"],
                                "n": ps["searched"], "sort": 30 + ps["searched"],
                                "act": {"t": "open", "v": ps["id"]}})
            _save_names()
            ins.sort(key=lambda x: -x["sort"])
            seen_h = set()
            ins = [i for i in ins if not (i["head"] in seen_h or seen_h.add(i["head"]))][:22]
            totals = {"sessions": len(per_session),
                      "wrote": sum(p["wrote"] for p in per_session),
                      "searched": sum(p["searched"] for p in per_session),
                      "rederived": sum(1 for p in per_session if p["rederived"]),
                      "turns": sum(p["turns"] for p in per_session)}
            _payload = json.dumps({
                "sessions": per_session[:60], "insights": ins, "totals": totals,
                "loops": [{"subject": v, "sessions": n} for v, n in loops],
                "edges": edges,
                "nodes": [{"id": v, "n": n} for v, n in word_counts.most_common(40)]})
            # NEVER ASSIGN A MODULE NAME INSIDE THIS METHOD. Python binds it as a local for the
            # WHOLE function, so the read at the top of this branch becomes an unbound local and
            # every request 500s. This file has now been bitten twice by that same rule, once by
            # a function-local `import collections`, once here. Write through globals() instead.
            globals()["_ANA"] = (_akey(), _payload)
            try:
                json.dump({"k": globals()["_ANA"][0], "p": _payload},
                          open(_ANA_CACHE, "w", encoding="utf-8"))
            except Exception:
                pass
            return self._send(200, _payload)
        if u.path == "/api/orphans":
            # BUILT AND NEVER USED AGAIN. The one measurement here that reaches outside the
            # transcripts into what is on the disk: 75 tools in ~/.local/bin and 68 skills in
            # ~/.claude/skills, every one of which cost a session to write.
            #
            # THE FIRST VERSION OF THIS WAS WRONG AND REPORTED THAT EVERYTHING WAS FINE, which is
            # the direction a check must never fail in. It took "born" from the file's mtime, but
            # mtime is when a file was last EDITED, so every tool touched today read as born today
            # and could have no later sessions at all. It flagged 2 of 143 and looked healthy.
            #
            # The fix removes the filesystem date from the question entirely. Born is the FIRST
            # session that mentions the name, used is how many sessions mention it after that one.
            # Both come from the same scan, so they cannot disagree with each other.
            # NEVER ON THE REQUEST PATH. The scan is warmed in a thread at start-up and cached
            # to disk, so this either answers instantly or says plainly that it is still counting.
            # A panel that takes two minutes is a panel nobody opens.
            if _ORPH is None:
                return self._send(200, json.dumps({"rows": [], "counting": True, "counts": {}}))
            rows = _ORPH
            never = [x for x in rows if x["used"] == 0]
            return self._send(200, json.dumps({
                "rows": rows,
                "counts": {"total": len(rows), "never": len(never),
                           "tools": sum(1 for x in rows if x["kind"] == "tool"),
                           "skills": sum(1 for x in rows if x["kind"] == "skill"),
                           "never_tools": sum(1 for x in never if x["kind"] == "tool"),
                           "never_skills": sum(1 for x in never if x["kind"] == "skill")}}))
        if u.path == "/api/live":
            # LIVE, WITHOUT A WEBSOCKET AND WITHOUT A POLL LOOP IN THE PAGE.
            #
            # The session being read here is the same file the CLI is appending to right now, so
            # the reader should show a turn arriving while he is looking at it. Server-sent events
            # are the right size for that: one long-lived GET, text over HTTP, automatic reconnect
            # in the browser, and no second protocol to keep alive. A websocket would buy
            # bidirectional traffic that nothing here needs.
            #
            # It sends the newest session's id and turn count whenever the file grows, plus a
            # keepalive comment so an idle connection is not dropped by anything in between.
            import time as _t
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last = None
            try:
                while True:
                    ss = sessions()
                    if ss:
                        top = ss[0]
                        sig = (top["id"], int(top["mtime"]), top.get("bytes", 0))
                        if sig != last:
                            last = sig
                            n = len(turns(top["path"]))
                            self.wfile.write(("data: %s\n\n" % json.dumps(
                                {"id": top["id"], "turns": n, "bytes": top.get("bytes", 0)}
                            )).encode())
                        else:
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                    _t.sleep(2.0)
            except Exception:
                return
        if u.path == "/api/deep":
            # The two corpora the live directory cannot see.
            nd = (q.get("q") or [""])[0].strip()
            if len(nd) < 3:
                return self._send(200, json.dumps({"hits": []}))
            return self._send(200, json.dumps({
                "q": nd, "history": hist_search(nd), "archive": old_search(nd)}))
        if u.path == "/api/unanswered":
            if _ASKS is None:
                return self._send(200, json.dumps({"rows": [], "counting": True}))
            qq = (q.get("q") or [""])[0].lower().strip()
            rows = _ASKS if not qq else [r for r in _ASKS if qq in r["text"].lower()]
            return self._send(200, json.dumps({"rows": rows[:80], "total": len(_ASKS)}))
        if u.path == "/api/digest":
            # THE DIGEST. He reads a finding, then twenty tool calls carry him past it and it is
            # gone. Scrolling back costs minutes and usually fails, so the finding is lost even
            # though it is written down. This is that page.
            #
            # IT IS BUILT FROM ARTEFACTS AND MARKERS, NEVER FROM A SUMMARY. A summary of a session
            # would have to be written by a model that was not there, and it would read plausibly
            # whether or not it was true. What IS checkable: which files were written (that is
            # what got built, exactly, with no judgement in it), which sentences carry correction
            # language (that is the purple team, in his own transcript), which carry deferral
            # language (that is the undone list), and the clock.
            q = urllib.parse.parse_qs(u.query)
            sid = (q.get("id") or [""])[0]
            m = [x for x in sessions() if x["id"] == sid]
            if not m:
                return self._send(404, json.dumps({"error": "no such session"}))
            ts = turns(m[0]["path"])
            nm = name_session(ts, m[0]["path"])

            built, tool_n = collections.Counter(), collections.Counter()
            durable = []
            for t in ts:
                for tool in t["tools"]:
                    if tool["kind"] != "call":
                        continue
                    tool_n[tool["name"]] += 1
                    if tool["name"] in ("Write", "Edit", "NotebookEdit"):
                        try:
                            fp = json.loads(tool["body"]).get("file_path", "")
                        except Exception:
                            fp = ""
                        if fp:
                            built[fp] += 1
                    elif tool["name"] == "Bash":
                        # A heredoc in Bash writes files too, and in this house most of them do.
                        for fp in re.findall(r"(?:cat >|tee)\s+([~/][\w./\-]+)", tool["body"])[:6]:
                            built[fp] += 1
            # A DURABLE WRITE IS A RECORDED FINDING. Ranked above everything else because it is
            # the one thing in a session that was meant to outlive it.
            DUR = re.compile(r"(FINDING|SKILL\.md|/memory/|MEMORY\.md|AGENTS\.md|_handoff/|"
                             r"METHOD\.md|STATE\.md|CLAUDE\.md|\.md$)", re.I)
            for fp, n in built.most_common():
                if DUR.search(fp):
                    durable.append({"path": fp, "n": n})

            SENT = re.compile(r"[^.!?\n]{40,300}[.!?]")
            CORR = re.compile(r"\b(corrected|was wrong|is wrong|i was wrong|disproven|disconfirm\w*|"
                              r"refuted|does not stand|does not hold|turns out|the real fault|"
                              r"root cause|the fault is|in fact|contradict\w*|false)\b", re.I)
            DEFER = re.compile(r"\b(deferred|not done|unbuilt|did not build|never started|"
                               r"still unresolved|left out|not yet built|pending|remains|"
                               r"next step|unaddressed|outstanding|todo)\b", re.I)
            VERDICT = re.compile(r"\b(the finding|the answer is|verdict|so the rule|the rule is|"
                                 r"which means|the measurement|measured|the signal|"
                                 r"this is why|the reason is|therefore)\b", re.I)

            def pull(rx, cap=10, want_num=False):
                out, seen = [], set()
                for t in ts:
                    if not t["text"] or t["prompt"]:
                        continue
                    for sent in SENT.findall(t["text"]):
                        sent = " ".join(sent.split())
                        if not rx.search(sent) or sent.lower() in seen:
                            continue
                        seen.add(sent.lower())
                        score = len(sent)
                        if re.search(r"\d", sent):
                            score += 120        # a claim with a number can be checked later
                        out.append({"n": t["n"], "text": sent, "score": score,
                                    "ts": (t["ts"] or "")[11:16]})
                out.sort(key=lambda x: -x["score"])
                return out[:cap]

            # HIS OWN ASKS THAT SIT UNANSWERED. A prompt is a question he wanted answered; one
            # near the end of a long session is the one most likely to have been buried.
            asks = [{"n": t["n"], "text": " ".join(t["text"].split())[:260],
                     "ts": (t["ts"] or "")[11:16]}
                    for t in ts if t["prompt"] and t["text"].rstrip().endswith("?")][-8:]

            stamps = [t["ts"] for t in ts if t["ts"]]
            mins = 0
            if len(stamps) > 1:
                try:
                    a_ = datetime.datetime.fromisoformat(stamps[0].replace("Z", "+00:00"))
                    b_ = datetime.datetime.fromisoformat(stamps[-1].replace("Z", "+00:00"))
                    mins = int((b_ - a_).total_seconds() / 60)
                except Exception:
                    mins = 0
            return self._send(200, json.dumps({
                "id": sid, "title": nm["title"], "subjects": nm["subjects"],
                "clock": {"mins": mins, "turns": len(ts),
                          "prompts": sum(1 for t in ts if t["prompt"]),
                          "start": stamps[0] if stamps else "", "end": stamps[-1] if stamps else ""},
                "wrote": nm["wrote"], "searched": nm["searched"], "rederived": nm["rederived"],
                "tools": tool_n.most_common(8),
                "built": [{"path": f, "n": n} for f, n in built.most_common(24)],
                "durable": durable[:12],
                "findings": pull(VERDICT, 8),
                "corrections": pull(CORR, 7),
                "deferred": pull(DEFER, 8),
                "asks": asks}))
        if u.path == "/api/vocab":
            return self._send(200, json.dumps({"vocab": _vocab()}))
        if u.path == "/api/queue":
            try:
                return self._send(200, json.dumps({"queue": open(QUEUE, encoding="utf-8").read()}))
            except Exception:
                return self._send(200, json.dumps({"queue": ""}))
        return self._send(404, json.dumps({"error": "no"}))

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            b = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, json.dumps({"error": "bad json"}))
        if u.path == "/api/queue":
            if b.get("clear"):
                open(QUEUE, "w").write("")
                return self._send(200, json.dumps({"ok": True, "cleared": True}))
            with open(QUEUE, "a", encoding="utf-8") as fh:
                fh.write("\n" + (b.get("text") or "").strip() + "\n")
            return self._send(200, json.dumps({"ok": True, "path": QUEUE}))
        return self._send(404, json.dumps({"error": "no"}))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=4477)
    a = ap.parse_args()
    os.chdir(HERE)
    import threading
    globals()["_PORT"] = a.port
    threading.Thread(target=_warm, daemon=True).start()
    socketserver.TCPServer.allow_reuse_address = True
    print("aka-read -> http://localhost:%d" % a.port, flush=True)
    print("queue     -> %s" % QUEUE, flush=True)
    with socketserver.ThreadingTCPServer(("127.0.0.1", a.port), H) as s:
        s.serve_forever()
