"""Parse, inspect and rewrite an ffmpeg command line and its filter graphs."""

import re
import shlex

# Options that take no value. Every other option consumes the next argument.
FLAGS = set("""
y n hide_banner nostdin stdin stats nostats vn an sn dn shortest re copyts start_at_zero
autorotate noautorotate accurate_seek noaccurate_seek seek_timestamp ignore_unknown copy_unknown
benchmark benchmark_all report xerror psnr bitexact fix_sub_duration find_stream_info dump hex
autoscale noautoscale isync recast_media version filters encoders decoders codecs formats
muxers demuxers pix_fmts hwaccels bsfs protocols layouts sample_fmts devices L deinterlace
print_graphs
""".split())

SHELL_STOP = {"|", "||", "&&", "&", ";", "|&"}
FILTER_OPTS_V = ("vf", "filter:v", "filter:v:0")
FILTER_OPTS_A = ("af", "filter:a", "filter:a:0")
FILTER_OPTS_C = ("filter_complex", "lavfi")
FILTER_OPTS = FILTER_OPTS_V + FILTER_OPTS_A + FILTER_OPTS_C
IMAGE_EXT = {"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff", "tga", "dpx", "exr"}
PROGRAM = re.compile(r"(?:^|[\\/])(?:ffmpeg|ffmpeg[-_.\w]*|ffmpeg\.exe)$", re.I)


def ext(url):
    """Lower-case file extension of a path or URL, without the dot."""
    name = re.split(r"[?#]", url)[0] if "://" in url else url
    m = re.search(r"\.([A-Za-z0-9]{1,5})$", name)
    return m.group(1).lower() if m else ""


def _split_windows(text):
    """Split like cmd.exe/PowerShell: quotes group, backslash is an ordinary character."""
    args, cur, quote, started = [], "", None, False
    for ch in text:
        if quote:
            if ch == quote:
                quote = None
            else:
                cur += ch
        elif ch == '"' or (ch == "'" and not cur):
            quote, started = ch, True
        elif ch.isspace():
            if cur or started:
                args.append(cur)
            cur, started = "", False
        else:
            cur += ch
            started = True
    if quote:
        raise ValueError("a %s quote is never closed" % quote)
    if cur or started:
        args.append(cur)
    return args


def tokenize(text):
    """Return (args, windows, had_smart_quotes) for a pasted command."""
    text = re.sub(r"\s\^\s*\r?\n\s*|\s`\r?\n\s*", " ", text)      # cmd and PowerShell continuations
    windows = bool(re.search(r"(?:^|[\s\"'=])[A-Za-z]:\\|\.exe\b", text))
    text = re.sub(r"\\\r?\n\s*", " ", text)
    smart = re.sub(r"(?<=[\s=])[\u201c\u201d]|[\u201c\u201d](?=\s|$)", '"', text)
    smart = re.sub(r"(?<=[\s=])[\u2018\u2019]|[\u2018\u2019](?=\s|$)", "'", smart)
    had_smart = smart != text
    text = smart.replace("\r", " ").replace("\n", " ")
    args = _split_windows(text) if windows else shlex.split(text)
    out = []
    for a in args:
        if a in SHELL_STOP or re.match(r"^(?:\d|&)?>>?(?:&\d)?", a):
            break
        out.append(a)
    return out, windows, had_smart


class Command:
    """An ffmpeg command as files with the options in front of each one."""

    def __init__(self, text):
        args, self.windows, self.smart_quotes = tokenize(text)
        start = next((i for i, a in enumerate(args) if PROGRAM.search(a)), None)
        if start is None:
            raise ValueError("no ffmpeg program name in it")
        self.program = args[start]
        self.files = []           # dicts: kind, url, opts [[name, value or None], ...]
        self.tail = []            # options after the last output
        self.missing_value = None
        opts, i, args = [], 0, args[start + 1:]
        while i < len(args):
            a = args[i]
            if a.startswith("-") and len(a) > 1 and not re.match(r"^-\d", a):
                name = a[1:]
                base = name.split(":")[0]
                if base in FLAGS:
                    opts.append([name, None])
                elif i + 1 >= len(args):
                    self.missing_value = name
                    opts.append([name, None])
                elif name == "i":
                    i += 1
                    self.files.append({"kind": "input", "url": args[i], "opts": opts})
                    opts = []
                else:
                    i += 1
                    opts.append([name, args[i]])
            else:
                self.files.append({"kind": "output", "url": a, "opts": opts})
                opts = []
            i += 1
        self.tail = opts

    # -- reading -----------------------------------------------------------
    @property
    def inputs(self):
        return [f for f in self.files if f["kind"] == "input"]

    @property
    def outputs(self):
        return [f for f in self.files if f["kind"] == "output"]

    @staticmethod
    def get(file, *names):
        """Last value of any of these options on one file, or None."""
        value = None
        for name, val in file["opts"]:
            if name in names:
                value = val if val is not None else True
        return value

    def codec(self, out, kind):
        """Codec chosen for v, a or s on an output, or None for the default."""
        names = {"v": ("c:v", "codec:v", "vcodec", "c:v:0", "c", "codec"),
                 "a": ("c:a", "codec:a", "acodec", "c:a:0", "c", "codec"),
                 "s": ("c:s", "codec:s", "scodec", "c:s:0", "c", "codec")}[kind]
        generic, specific = None, None
        for name, val in out["opts"]:
            if name in names:
                if name in ("c", "codec"):
                    generic = val
                else:
                    specific = val
        return specific or generic

    # -- editing -----------------------------------------------------------
    def drop(self, file, *names):
        file["opts"] = [o for o in file["opts"] if o[0] not in names]

    def set(self, file, name, value, aliases=()):
        """Set an option in place, or append it."""
        for o in file["opts"]:
            if o[0] == name or o[0] in aliases:
                o[1] = value
                return
        file["opts"].append([name, value])

    def set_codec(self, out, kind, value):
        alias = {"v": ("codec:v", "vcodec", "c:v:0"), "a": ("codec:a", "acodec", "c:a:0"),
                 "s": ("codec:s", "scodec", "c:s:0")}[kind]
        self.set(out, "c:" + kind, value, alias)

    def stop_copy(self, out, kind):
        """Let ffmpeg encode this stream type while the other one is still copied."""
        other = "a" if kind == "v" else "v"
        opts = []
        for name, val in out["opts"]:
            if val == "copy" and name in ("c", "codec"):
                opts.append(["c:" + other, "copy"])
            elif val == "copy" and (name in ("%scodec" % kind,) or
                                    re.match(r"^(?:c|codec):%s(?::0)?$" % kind, name)):
                continue
            else:
                opts.append([name, val])
        out["opts"] = opts

    def edit_filters(self, fn, names=FILTER_OPTS):
        """Apply fn(segments) to every filter graph; True when something changed."""
        changed = False
        for f in self.files:
            for o in f["opts"]:
                if o[0] in names and o[1]:
                    segs = split_graph(o[1])
                    fn(segs)
                    new = join_graph(segs)
                    if new != o[1]:
                        o[1], changed = new, True
        return changed

    def graphs(self, names=FILTER_OPTS):
        return [(f, o[0], o[1]) for f in self.files for o in f["opts"]
                if o[0] in names and o[1]]

    # -- writing -----------------------------------------------------------
    def quote(self, arg):
        if arg and re.match(r"^[\w@%+=:,./-]+$", arg):
            return arg
        if self.windows or not re.search(r'["$`!]|\\(?:\\|\n|$)', arg):
            return '"%s"' % arg.replace('"', '\\"')
        return shlex.quote(arg)

    def render(self):
        lines, opts_text = [], lambda opts: [
            "-" + n if v is None else "-%s %s" % (n, self.quote(v)) for n, v in opts]
        for f in self.files:
            parts = opts_text(f["opts"])
            if f["kind"] == "input":
                parts.append("-i " + self.quote(f["url"]))
            else:
                parts.append(self.quote(f["url"]))
            lines.append(" ".join(parts))
        if self.tail:
            lines.append(" ".join(opts_text(self.tail)))
        prog = self.quote(self.program)
        joined = " ".join([prog] + lines)
        if len(joined) <= 100 or self.windows:
            return joined
        return " \\\n  ".join([prog + " " + lines[0]] + lines[1:])


def split_graph(graph):
    """Split a filter graph into dicts: pre (labels), name, args, post (labels), sep."""
    parts, cur, quote, i, depth = [], "", False, 0, 0
    while i < len(graph):
        ch = graph[i]
        if ch == "\\" and not quote and i + 1 < len(graph):
            cur += graph[i:i + 2]
            i += 2
            continue
        if ch == "'":
            quote = not quote
        if not quote:
            depth += {"[": 1, "]": -1}.get(ch, 0)
        if ch in ",;" and not quote and depth <= 0:
            parts.append((cur, ch))
            cur = ""
        else:
            cur += ch
        i += 1
    parts.append((cur, ""))
    segs = []
    for text, sep in parts:
        pre = re.match(r"\s*(?:\[[^\[\]]*\]\s*)*", text).group(0)
        rest = text[len(pre):]
        m = re.search(r"(?:\s*\[[^\[\]]*\])*\s*$", rest)
        body, post = rest[:m.start()], rest[m.start():]
        name, eq, args = body.partition("=")
        segs.append({"pre": pre, "name": name, "eq": eq, "args": args, "post": post, "sep": sep})
    return segs


def join_graph(segs):
    return "".join(s["pre"] + s["name"] + s["eq"] + s["args"] + s["post"] + s["sep"] for s in segs)


def filter_names(graph):
    """Filter names used in a graph, without @instance suffixes."""
    return [s["name"].strip().split("@")[0] for s in split_graph(graph)]


def even_size(args):
    """Make the W:H (or w=, h=) arguments of scale/crop produce even numbers."""
    def fix(value):
        v = value.strip()
        if v == "-1":
            return "-2"
        if re.match(r"^\d+$", v):
            return str(int(v) - int(v) % 2) if int(v) > 1 else v
        if re.search(r"[a-z]", v) and not re.match(r"^trunc\(.*/2\)\*2$", v) and \
                v not in ("iw", "ih") and re.search(r"[*/+-]", v):
            return "trunc((%s)/2)*2" % v if "," not in v else value
        if v in ("iw", "ih", "in_w", "in_h"):
            return "trunc(%s/2)*2" % v
        return value
    parts = args.split(":")
    for i, p in enumerate(parts):
        m = re.match(r"^(w|h|width|height|out_w|out_h)=(.*)$", p)
        if m:
            parts[i] = "%s=%s" % (m.group(1), fix(m.group(2)))
        elif i < 2 and "=" not in p:
            parts[i] = fix(p)
    out = ":".join(parts)
    if "force_original_aspect_ratio" in out and "force_divisible_by" not in out:
        out += ":force_divisible_by=2"
    return out
