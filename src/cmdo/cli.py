"""cmdo - a mini Google for the terminal.

Answers three questions, entirely offline:
  what does this command do, what command do I need, is it on my machine.
"""

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap

VERSION = "1.0.0"

COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
WIDTH = min(shutil.get_terminal_size((80, 24)).columns, 88)


def _paint(code):
    def wrap(text):
        return "\033[%sm%s\033[0m" % (code, text) if COLOR else str(text)
    return wrap


bold = _paint("1")
dim = _paint("2")
red = _paint("31")
green = _paint("32")
yellow = _paint("33")
blue = _paint("34")
magenta = _paint("35")
cyan = _paint("36")


def quoted(name):
    """Entry names like | and 2>&1 need quoting before they can be typed back in."""
    return name if re.fullmatch(r"[\w.-]+( [\w.-]+)*", name) else "'%s'" % name


def para(text, indent="  "):
    return textwrap.fill(text, width=WIDTH, initial_indent=indent, subsequent_indent=indent)


# --------------------------------------------------------------------------
# knowledge base
# --------------------------------------------------------------------------

def db_paths():
    """Where to look for the knowledge base, in order of preference."""
    here = os.path.dirname(os.path.realpath(__file__))
    env = os.environ.get("CMDO_DB")
    if env:
        yield env
    # shipped inside the installed package
    yield os.path.join(here, "data", "commands.json")
    # running straight from a source checkout
    yield os.path.join(here, "..", "..", "data", "commands.json")
    yield os.path.expanduser("~/.local/share/cmdo/commands.json")
    yield "/usr/local/share/cmdo/commands.json"


def load_db():
    for path in db_paths():
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh).get("commands", [])
    die("knowledge base not found. Set CMDO_DB to the path of commands.json.")


def die(msg, code=1):
    print(red("cmdo: ") + msg, file=sys.stderr)
    sys.exit(code)


# --------------------------------------------------------------------------
# live system probing
# --------------------------------------------------------------------------

def capture(args, timeout=2):
    """Run a command, return its stdout or '' - never raises."""
    try:
        out = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=timeout, text=True,
        )
        return out.stdout.strip()
    except Exception:
        return ""


def installed_commands():
    """Every executable name on PATH."""
    names = set()
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory or not os.path.isdir(directory):
            continue
        try:
            entries = os.scandir(directory)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_file() and os.access(entry.path, os.X_OK):
                    names.add(entry.name)
            except OSError:
                continue
    return names


def deoverstrike(text):
    """man renders bold as 'x\\bx' and underline as '_\\bx'. Strip that back to plain text."""
    return re.sub(r".\x08", "", text)


def man_summary(name, timeout=3):
    """The one-line description from a man page's NAME section, or ''."""
    env = dict(os.environ, MANWIDTH="100", MANPAGER="cat", PAGER="cat", LC_ALL="C")
    try:
        out = subprocess.run(
            ["man", name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=timeout, text=True, env=env,
        ).stdout
    except Exception:
        return ""

    lines = deoverstrike(out).splitlines()
    for index, line in enumerate(lines):
        if line.strip() != "NAME":
            continue
        chunk = []
        for following in lines[index + 1:index + 6]:
            stripped = following.strip()
            # the NAME block ends at a blank line or the next section heading
            if not stripped or re.fullmatch(r"[A-Z][A-Z ]{2,}", stripped):
                break
            chunk.append(stripped)
        body = " ".join(chunk)
        # "netstat - show network status" -> "show network status"
        body = re.sub(r"^[\w.,+ -]*?\s+[-–]+\s+", "", body, count=1)
        return re.sub(r"\s+", " ", body).strip()
    return ""


def man_summaries(names, workers=8):
    """Look up many man descriptions at once. Returns {name: description}."""
    if not names:
        return {}
    try:
        from concurrent.futures import ThreadPoolExecutor
    except ImportError:
        return {n: man_summary(n) for n in names}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = pool.map(man_summary, names)
    return {name: text for name, text in zip(names, results) if text}


def version_of(name):
    for flag in ("--version", "-version", "-V"):
        out = capture([name, flag], timeout=2)
        if out:
            first = out.splitlines()[0].strip()
            if first and len(first) < 90:
                return first
    return ""


# --------------------------------------------------------------------------
# matching
# --------------------------------------------------------------------------

STOPWORDS = {
    "a", "an", "the", "how", "do", "does", "i", "to", "my", "in", "of", "on",
    "for", "with", "and", "is", "it", "can", "use", "using", "command",
    "commands", "terminal", "shell", "want", "need", "get", "that", "this",
    "from", "at", "be", "by", "or", "what", "which", "some", "there", "way",
    "please", "me", "you", "am", "are", "should", "would", "could", "all",
}


def tokenize(text):
    return re.findall(r"[a-z0-9_.]+|[|&><*?$~!]+", text.lower())


def score(entry, tokens, raw):
    """Weighted keyword scoring. Higher is better, 0 means no match."""
    points = 0.0
    matched = set()
    name = entry["name"].lower()
    keywords = [k.lower() for k in entry.get("keywords", [])]
    summary = entry.get("summary", "").lower()
    detail = entry.get("detail", "").lower()

    for keyword in keywords:
        if len(keyword) > 3 and keyword in raw:
            points += 10
            matched.update(t for t in tokenize(keyword) if t in tokens)

    for token in tokens:
        if token == name or name.startswith(token + " "):
            points += 6
            matched.add(token)
            continue

        hit = False
        if any(token in keyword for keyword in keywords):
            points += 4
            hit = True
        if contains(summary, token):
            points += 3
            hit = True
        if contains(detail, token):
            points += 1
            hit = True
        if not hit and len(token) > 3:
            pool = [name] + keywords
            best = max((difflib.SequenceMatcher(None, token, c).ratio() for c in pool), default=0)
            if best >= 0.82:
                points += 3
                hit = True
        if hit:
            matched.add(token)

    if points == 0:
        return 0.0
    coverage = len(matched) / max(len(tokens), 1)
    priority = 1.15 if entry.get("category") == "operator" else 1.0
    return points * (0.4 + 0.6 * coverage) * priority


def contains(haystack, token):
    if token.isalnum():
        return re.search(r"\b%s" % re.escape(token), haystack) is not None
    return token in haystack


def suggest(name, pool, limit=3):
    return difflib.get_close_matches(name, sorted(pool), n=limit, cutoff=0.62)


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

def show_entry(entry, where=None, compact=False):
    header = bold(cyan(entry["name"]))
    category = entry.get("category", "")
    if category:
        header += dim("  · " + category)
    print()
    print("  " + header)
    print(para(entry.get("summary", ""), indent="  "))

    if not compact and entry.get("detail"):
        print()
        print(para(entry["detail"], indent="  "))

    examples = entry.get("examples", [])
    if examples:
        print()
        print("  " + dim("EXAMPLES"))
        for example in (examples[:2] if compact else examples):
            print("    " + green(example["cmd"]))
            if example.get("note"):
                print("      " + dim(example["note"]))

    if not compact and entry.get("when"):
        print()
        print(para(yellow("When to reach for it: ") + entry["when"], indent="  "))

    if not compact and entry.get("see_also"):
        print()
        print("  " + dim("SEE ALSO  ") + dim(" · ").join(entry["see_also"]))

    if where:
        print("  " + dim("ON THIS SYSTEM  ") + where)
    print()


# --------------------------------------------------------------------------
# subcommands
# --------------------------------------------------------------------------

def cmd_explain(name, db):
    lookup = {e["name"].lower(): e for e in db}
    entry = lookup.get(name.lower())

    if entry:
        base = entry["name"].split()[0]
        show_entry(entry, where=shutil.which(base) or None)
        return 0

    path = shutil.which(name)
    near = suggest(name, set(lookup) | installed_commands())
    near = [n for n in near if n != name]

    if path:
        description = man_summary(name)
        print()
        print("  " + bold(cyan(name)) + dim("  · not in cmdo's database"))
        if description:
            print(para(description))
        else:
            print(para("No man page description available on this system."))
        print()
        print("  " + dim("ON THIS SYSTEM  ") + path)
        print(para(dim("Try: man %s" % name)))
        print()
        return 0

    print()
    print(para(red("Unknown command: ") + bold(name)))
    if near:
        print()
        print(para("Did you mean " + " or ".join(bold(cyan(n)) for n in near) + "?"))
        print(para(dim("Run: cmdo %s" % quoted(near[0]))))
    else:
        print()
        print(para("It is not in cmdo's database and not installed on this system."))
        print(para(dim('Try: cmdo how "%s"  to search by what you want to do.' % name)))
    print()
    return 1


def cmd_how(query, db):
    raw = query.lower().strip()
    if not raw:
        die('describe what you want to do, e.g. cmdo how "join two commands"')

    tokens = [t for t in tokenize(raw) if t not in STOPWORDS]
    if not tokens:
        tokens = tokenize(raw)

    ranked = sorted(
        ((score(e, tokens, raw), e) for e in db),
        key=lambda pair: (-pair[0], pair[1]["name"]),
    )
    hits = [(s, e) for s, e in ranked if s >= 4.0][:3]

    print()
    print("  " + dim("how to: ") + bold(query.strip()))

    if not hits:
        print()
        print(para(yellow("No confident match.")))
        names = [e["name"] for _, e in ranked[:3] if _ > 0]
        if names:
            print(para("Closest guesses: " + ", ".join(cyan(n) for n in names)))
        print(para(dim("Try fewer, plainer words - e.g. \"find text in files\".")))
        print()
        return 1

    top = hits[0][0]
    for rank, (points, entry) in enumerate(hits, 1):
        strength = "strong match" if points >= top * 0.85 else "also relevant"
        print()
        print("  %s %s   %s" % (dim("%d." % rank), bold(cyan(entry["name"])), dim(strength)))
        print(para(entry.get("summary", ""), indent="     "))
        if entry.get("when"):
            print(para(yellow("Use it when ") + entry["when"], indent="     "))
        for example in entry.get("examples", [])[:2]:
            print("       " + green(example["cmd"]))
            if example.get("note"):
                print("         " + dim(example["note"]))

    print()
    print(para(dim("Full detail:  cmdo %s" % quoted(hits[0][1]["name"]))))
    print()
    return 0


def cmd_have(name, db):
    path = shutil.which(name)
    lookup = {e["name"].lower(): e for e in db}
    entry = lookup.get(name.lower())

    print()
    if path:
        real = os.path.realpath(path)
        print("  " + green("yes") + "  " + bold(name) + " is installed")
        print("    " + dim("path     ") + path)
        if real != path:
            print("    " + dim("real     ") + real)
        version = version_of(name)
        if version:
            print("    " + dim("version  ") + version)
        summary = entry.get("summary") if entry else man_summary(name)
        if summary:
            print("    " + dim("what     ") + summary)
        print()
        return 0

    print("  " + red("no") + "   " + bold(name) + " is not on your PATH")
    if entry:
        print()
        print(para("cmdo knows it though: " + entry["summary"], indent="    "))
    near = [n for n in suggest(name, installed_commands()) if n != name]
    if near:
        print()
        print(para("Installed and similar: " + ", ".join(cyan(n) for n in near), indent="    "))
    print()
    return 1


def cmd_search(keyword, db):
    keyword = keyword.lower()
    matches = sorted(n for n in installed_commands() if keyword in n.lower())

    print()
    if not matches:
        print(para(yellow("No installed command matches ") + bold(keyword)))
        near = suggest(keyword, installed_commands(), limit=5)
        if near:
            print(para("Close names: " + ", ".join(cyan(n) for n in near)))
        print()
        return 1

    capped = matches[:60]
    lookup = {e["name"].lower(): e for e in db}
    unknown = [n for n in capped if n.lower() not in lookup]
    descriptions = man_summaries(unknown)

    print("  " + bold("%d" % len(matches)) + " installed command%s matching %s"
          % ("" if len(matches) == 1 else "s", bold(cyan(keyword))))
    print()
    pad = max(len(n) for n in capped) + 2
    for name in capped:
        entry = lookup.get(name.lower())
        note = entry["summary"] if entry else descriptions.get(name, "")
        note = textwrap.shorten(note, width=max(WIDTH - pad - 4, 24), placeholder="...") if note else ""
        marker = cyan(name.ljust(pad)) if entry else name.ljust(pad)
        print("  " + marker + dim(note))

    if len(matches) > len(capped):
        print()
        print(para(dim("... and %d more." % (len(matches) - len(capped)))))
    print()
    return 0


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

HELP = """
  {title} - a mini Google for the terminal

  {usage}
    cmdo <command>           Explain a command in plain English
    cmdo how "<task>"        Find the right command for what you want to do
    cmdo have <command>      Check if a command is installed, and where
    cmdo search <keyword>    List installed commands matching a keyword

  {examples}
    cmdo grep
    cmdo how "join two commands"
    cmdo have docker
    cmdo search net

  {options}
    -h, --help       Show this help
    -v, --version    Show version
        --no-color   Disable colored output

  Everything runs offline. No API keys, no network.
"""


def usage():
    print(HELP.format(
        title=bold(cyan("cmdo")),
        usage=dim("USAGE"),
        examples=dim("EXAMPLES"),
        options=dim("OPTIONS"),
    ))


def main(argv):
    global COLOR

    if "--no-color" in argv:
        argv = [a for a in argv if a != "--no-color"]
        COLOR = False

    if not argv or argv[0] in ("-h", "--help", "help"):
        usage()
        return 0

    if argv[0] in ("-v", "--version", "version"):
        print("cmdo %s" % VERSION)
        return 0

    db = load_db()
    action, rest = argv[0], argv[1:]

    if action == "how":
        return cmd_how(" ".join(rest), db)
    if action == "have":
        if not rest:
            die("which command? e.g. cmdo have docker")
        return cmd_have(rest[0], db)
    if action == "search":
        if not rest:
            die("search for what? e.g. cmdo search net")
        return cmd_search(rest[0], db)

    # bare `cmdo <command>` - allow multi-word names like `git commit`
    if rest:
        joined = " ".join([action] + rest)
        if any(e["name"].lower() == joined.lower() for e in db):
            return cmd_explain(joined, db)
    return cmd_explain(action, db)


def run():
    """Console-script entry point."""
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)


if __name__ == "__main__":
    run()
