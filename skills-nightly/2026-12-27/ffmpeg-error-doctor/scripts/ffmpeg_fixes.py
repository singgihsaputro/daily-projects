"""Edits that turn a failing ffmpeg command into a working one.

Every function takes (cmd, run, match) and returns a short description of what it
changed, or None when the change cannot be made without guessing. `match` is the
regex match on the log line, or None when the problem was found in the command.
"""

import difflib
import posixpath
import re

from ffmpeg_command import (FILTER_OPTS, FILTER_OPTS_A, FILTER_OPTS_C, FILTER_OPTS_V, IMAGE_EXT,
                            even_size, ext, split_graph)
from ffmpeg_names import ENCODERS, FILTERS

X264_PRESETS = ("ultrafast superfast veryfast faster fast medium slow slower veryslow "
                "placebo").split()
MOVFLAGS = ("faststart frag_keyframe empty_moov default_base_moof separate_moof "
            "use_metadata_tags negative_cts_offsets write_colr").split()
HW_SUFFIX = re.compile(r"_(nvenc|qsv|vaapi|amf|videotoolbox|v4l2m2m|omx|mf|vulkan)$")
SOFTWARE = {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1", "vp9": "libvpx-vp9",
            "mjpeg": "mjpeg"}
SAFE_ENCODER = {"libfdk_aac": "aac", "libfaac": "aac", "aac_at": "aac", "opus": "libopus",
                "vorbis": "libvorbis", "mp3": "libmp3lame", "x264": "libx264", "x265": "libx265",
                "h265": "libx265", "libh264": "libx264", "vp9": "libvpx-vp9", "vp8": "libvpx",
                "av1": "libsvtav1", "libx264x": "libx264"}


def closest(word, options, cutoff=0.7):
    hit = difflib.get_close_matches(word, sorted(options), 1, cutoff)
    return hit[0] if hit else None


def _each_output(cmd, fn):
    return any([bool(fn(o)) for o in cmd.outputs])


def even(cmd, run, m):
    seen = []

    def fix(segs):
        for s in segs:
            if s["name"].strip() in ("scale", "crop") and s["args"]:
                s["args"] = even_size(s["args"])
                seen.append(1)
    changed = cmd.edit_filters(fix)
    if changed:
        return "made the scale/crop size even (-2 instead of -1, odd numbers rounded down)"
    if seen or any(o[0] in FILTER_OPTS_C for f in cmd.files for o in f["opts"]) or not cmd.outputs:
        return None
    out = cmd.outputs[0]
    old = cmd.get(out, *FILTER_OPTS_V)
    even_up = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    cmd.set(out, "vf", old + "," + even_up if old else even_up, FILTER_OPTS_V)
    return "added a scale filter that rounds the picture down to an even size"


def yuv420p(cmd, run, m):
    done = False
    for o in cmd.outputs:
        if (cmd.codec(o, "v") or "") != "copy" and ext(o["url"]) not in IMAGE_EXT | {"gif"}:
            cmd.set(o, "pix_fmt", "yuv420p", ("pix_fmt:v",))
            done = True
    return "added -pix_fmt yuv420p" if done else None


def hvc1(cmd, run, m):
    done = False
    for o in cmd.outputs:
        if ext(o["url"]) in ("mp4", "mov", "m4v"):
            cmd.set(o, "tag:v", "hvc1", ("vtag",))
            done = True
    return "added -tag:v hvc1" if done else None


def stop_copy(cmd, run, m):
    done = []
    for o in cmd.outputs:
        for kind, names in (("v", FILTER_OPTS_V), ("a", FILTER_OPTS_A)):
            if cmd.get(o, *names) and cmd.codec(o, kind) == "copy":
                cmd.stop_copy(o, kind)
                done.append({"v": "video", "a": "audio"}[kind])
        if cmd.get(o, *FILTER_OPTS_C) and cmd.codec(o, "v") == "copy":
            cmd.stop_copy(o, "v")
            done.append("video")
    return "re-encoded the filtered %s instead of copying it" % " and ".join(done) if done else None


def optional_map(cmd, run, m):
    done = []
    for o in cmd.outputs:
        maps = [x for x in o["opts"] if x[0] == "map"]
        for x in maps:
            f = re.match(r"^(\d+):([as])(?::\d+)?$", x[1] or "")
            if f and len(maps) > 1 and int(f.group(1)) < len(run.inputs) and \
                    not any(s["type"][0].lower() == f.group(2)
                            for s in run.inputs[int(f.group(1))]["streams"]):
                x[1] += "?"
                done.append(x[1])
    return "made the map optional (%s)" % ", ".join(done) if done else None


def concat_safe(cmd, run, m):
    for f in cmd.inputs:
        if cmd.get(f, "f") == "concat" and cmd.get(f, "safe") != "0":
            i = [o[0] for o in f["opts"]].index("f")
            cmd.drop(f, "safe")
            f["opts"].insert(i + 1, ["safe", "0"])
            return "added -safe 0 before the list file"
    return None


def container_codec(cmd, run, m):
    """Pick codecs the output container accepts."""
    done = []
    for o in cmd.outputs:
        e, v, a, s = ext(o["url"]), cmd.codec(o, "v"), cmd.codec(o, "a"), cmd.codec(o, "s")
        subs = [x for i in run.inputs for x in i["streams"] if x["type"] == "Subtitle"]
        text_subs = all(x["codec"] in ("subrip", "ass", "ssa", "webvtt", "mov_text", "srt")
                        for x in subs)
        if e in ("mp4", "m4v", "mov"):
            if s in ("copy", "srt", "subrip", "ass", "ssa", "webvtt") and subs and text_subs:
                cmd.set_codec(o, "s", "mov_text")
                done.append("-c:s mov_text")
        elif e == "webm":
            if v == "copy" and not _in_codec(run, "Video", ("vp8", "vp9", "av1")) or \
                    v and v != "copy" and not re.search(r"vp8|vpx|vp9|av1", v):
                cmd.stop_copy(o, "v")
                cmd.set_codec(o, "v", "libvpx-vp9")
                done.append("-c:v libvpx-vp9")
            if a == "copy" and not _in_codec(run, "Audio", ("opus", "vorbis")) or \
                    a and a != "copy" and "opus" not in a and "vorbis" not in a:
                cmd.stop_copy(o, "a")
                cmd.set_codec(o, "a", "libopus")
                done.append("-c:a libopus")
        elif e in ("m4a", "mp3") and a == "copy":
            enc = {"m4a": "aac", "mp3": "libmp3lame"}[e]
            cmd.stop_copy(o, "a")
            cmd.set_codec(o, "a", enc)
            done.append("-c:a " + enc)
        elif e == "gif" and v:
            cmd.drop(o, "c:v", "codec:v", "vcodec", "c", "codec")
            done.append("no video encoder option (GIF picks its own)")
    return "used codecs the file type accepts: " + ", ".join(done) if done else None


def _in_codec(run, kind, names):
    found = [s["codec"] for i in run.inputs for s in i["streams"] if s["type"] == kind]
    return bool(found) and all(c in names for c in found)


def software_encoder(cmd, run, m):
    done = []
    for f in cmd.inputs:
        for n in ("hwaccel", "hwaccel_output_format", "hwaccel_device"):
            if cmd.get(f, n):
                cmd.drop(f, n)
        dec = cmd.get(f, "c:v", "vcodec", "codec:v")
        if dec and re.search(r"_(cuvid|qsv)$", str(dec)):
            cmd.drop(f, "c:v", "vcodec", "codec:v")
    for f in cmd.files:
        cmd.drop(f, "init_hw_device", "vaapi_device", "qsv_device", "filter_hw_device")
    for o in cmd.outputs:
        v = cmd.codec(o, "v") or ""
        hw = HW_SUFFIX.search(v)
        if hw and v[:hw.start()] in SOFTWARE:
            new = SOFTWARE[v[:hw.start()]]
            cmd.set_codec(o, "v", new)
            quality = cmd.get(o, "cq", "cq:v", "qp", "global_quality")
            cmd.drop(o, "cq", "cq:v", "qp", "global_quality", "rc", "rc:v", "tune", "multipass",
                     "spatial-aq", "temporal-aq", "rc-lookahead", "gpu", "look_ahead", "surfaces")
            if cmd.get(o, "preset") not in X264_PRESETS or new == "libsvtav1":
                cmd.drop(o, "preset", "preset:v")
            if quality and not cmd.get(o, "crf"):
                cmd.set(o, "crf", quality)
            done.append("%s instead of %s" % (new, v))

    def clean(segs):
        gone = ("hwupload", "hwupload_cuda", "hwdownload", "hwmap")
        for i, s in enumerate(segs):
            s["name"] = re.sub(r"^(scale|overlay|yadif)_(cuda|npp|qsv|vaapi)$", r"\1", s["name"])
            if s["name"] in gone and not s["pre"] and not s["post"]:
                s["drop"] = True
        kept = [s for s in segs if not s.get("drop")]
        if kept:
            kept[-1]["sep"] = ""
            segs[:] = kept
    if done:
        cmd.edit_filters(clean)
    return "used the software encoder " + ", ".join(done) if done else None


def vaapi_upload(cmd, run, m):
    for o in cmd.outputs:
        if str(cmd.codec(o, "v")).endswith("_vaapi"):
            old = cmd.get(o, *FILTER_OPTS_V)
            if old and "hwupload" in old:
                return None
            cmd.set(o, "vf", (old + "," if old else "") + "format=nv12,hwupload", FILTER_OPTS_V)
            if not any(cmd.get(f, "vaapi_device", "init_hw_device") for f in cmd.files):
                cmd.files[0]["opts"].insert(0, ["vaapi_device", "/dev/dri/renderD128"])
            return "added -vaapi_device and format=nv12,hwupload"
    return None


def known_encoder(cmd, run, m):
    done = []
    for o in cmd.outputs:
        for x in o["opts"]:
            if not re.match(r"^(?:c|codec)(?::[vas](?::\d+)?)?$|^[vas]codec$", x[0]) or not x[1]:
                continue
            if m is not None and x[1] != m.group("name"):
                continue
            if m is None and (x[1] in ENCODERS or x[1] in ("copy", "h264", "hevc", "vp8", "vp9",
                                                           "av1", "mp3", "vorbis", "webp")):
                continue
            if HW_SUFFIX.search(x[1]) and x[1] in ENCODERS:
                return software_encoder(cmd, run, m)
            new = SAFE_ENCODER.get(x[1])
            if not new and x[1] not in ENCODERS:
                family = re.match(r"^(h264|hevc|av1)_", x[1])
                new = SOFTWARE[family.group(1)] if family else closest(
                    x[1], [e for e in ENCODERS if not HW_SUFFIX.search(e)])
            if new and new != x[1]:
                done.append("%s instead of %s" % (new, x[1]))
                x[1] = new
    return "used " + ", ".join(done) if done else None


def opus_encoder(cmd, run, m):
    done = []
    for o in cmd.outputs:
        for x in o["opts"]:
            if x[1] in ("opus", "vorbis") and re.match(r"^(c|codec):a|^acodec$", x[0]):
                x[1] = "lib" + x[1]
                done.append(x[1])
    return "used %s, the stable encoder" % done[0] if done else None


def strict(cmd, run, m):
    for o in cmd.outputs:
        cmd.set(o, "strict", "-2")
    return "added -strict -2" if cmd.outputs else None


def filter_name(cmd, run, m):
    done = []

    def fix(segs):
        for s in segs:
            name = s["name"].strip().split("@")[0]
            bare = name.strip("\"'\u201c\u201d\u2018\u2019 ")
            if bare != name and bare in FILTERS:
                s["name"] = bare
                s["args"] = s["args"].rstrip("\"'\u201c\u201d\u2018\u2019")
                done.append("removed the stray quotes around %s" % bare)
            elif name and name not in FILTERS and re.match(r"^\w+$", name):
                new = closest(name, FILTERS)
                if new:
                    s["name"] = new
                    done.append("filter %s instead of %s" % (new, name))
    cmd.edit_filters(fix)
    if cmd.smart_quotes and not done:
        return "replaced curly quotes by straight ones"
    return ", ".join(done) if done else None


def empty_filter(cmd, run, m):
    done = []

    def fix(segs):
        for i in range(len(segs) - 1, -1, -1):
            s = segs[i]
            if not (s["name"].strip() or s["args"] or s["pre"].strip() or s["post"].strip()):
                if i == len(segs) - 1 and i:
                    segs[i - 1]["sep"] = ""
                del segs[i]
                done.append(1)
    cmd.edit_filters(fix)
    return "removed the empty filter between two separators" if done else None


def trailing(cmd, run, m):
    if not cmd.tail or not cmd.outputs or cmd.missing_value:
        return None
    names = ", ".join("-" + o[0] for o in cmd.tail)
    cmd.outputs[-1]["opts"] += cmd.tail
    cmd.tail = []
    return "moved %s in front of the output file" % names


OUTPUT_ONLY = re.compile(r"^(crf|preset|tune|profile(:v)?|b(:[va])?|maxrate|bufsize|map|vf|af|"
                         r"filter(:[va])?|filter_complex|movflags|pix_fmt|shortest|q(:[va])?|"
                         r"qscale(:v)?|frames(:v)?|vframes|g|level(:v)?|tag:v|ac|ar|bsf(:[va])?)$")
INPUT_ONLY = ("hwaccel", "hwaccel_output_format", "hwaccel_device", "stream_loop", "re",
              "loop", "safe", "pattern_type", "framerate")


def side_of_input(cmd, run, m):
    """Move options to the side of the input they belong to."""
    if not cmd.inputs or not cmd.outputs:
        return None
    named = m.groupdict().get("opt") if m is not None else None
    moved = []
    for f in cmd.inputs:
        raw = cmd.get(f, "f") in ("rawvideo", "image2", "s16le", "x11grab", "gdigrab", "dshow",
                                  "v4l2", "avfoundation", "lavfi")
        for o in list(f["opts"]):
            encoder = re.match(r"^(c|codec)(:[va])?$|^[va]codec$", o[0]) and o[1] in ENCODERS and \
                re.search(r"^lib(x26|mp3|fdk|vpx|svt|opus)|nvenc|vaapi|videotoolbox|_amf", o[1] or "")
            if encoder or o[0] == named or (OUTPUT_ONLY.match(o[0]) and not raw and
                                            o[0] not in ("ac", "ar", "b", "pix_fmt")):
                f["opts"].remove(o)
                cmd.outputs[0]["opts"].insert(len(moved), o)
                moved.append("-" + o[0])
    if named and not moved:
        for out in cmd.outputs:
            for o in list(out["opts"]):
                if o[0] == named and o[0] in INPUT_ONLY:
                    out["opts"].remove(o)
                    cmd.inputs[0]["opts"].append(o)
                    return "moved -%s in front of -i" % o[0]
    return "moved %s behind the inputs" % ", ".join(moved) if moved else None


def one_frame(cmd, run, m):
    for o in cmd.outputs:
        if ext(o["url"]) in IMAGE_EXT and "%" not in o["url"]:
            cmd.drop(o, "vframes")
            cmd.set(o, "frames:v", "1", ("frames",))
            cmd.set(o, "update", "1")
            return "added -frames:v 1 -update 1 to write a single picture"
    return None


def glob_input(cmd, run, m):
    for i, f in enumerate(cmd.files):
        if f["kind"] != "input":
            continue
        if re.search(r"[*?]", f["url"]) and "://" not in f["url"] and \
                cmd.get(f, "pattern_type") != "glob" and not cmd.windows:
            f["opts"].append(["pattern_type", "glob"])
            return "added -pattern_type glob and quoted the pattern"
        e, extra = ext(f["url"]), 0
        if e not in IMAGE_EXT:
            continue
        for g in cmd.files[i + 1:]:       # the shell already expanded the pattern
            if g["kind"] == "output" and not g["opts"] and ext(g["url"]) == e and \
                    posixpath.dirname(g["url"]) == posixpath.dirname(f["url"]):
                extra += 1
            else:
                break
        if extra:
            f["opts"].append(["pattern_type", "glob"])
            f["url"] = posixpath.join(posixpath.dirname(f["url"]), "*." + e)
            del cmd.files[i + 1:i + 1 + extra]
            return "added -pattern_type glob and quoted the pattern"
    return None


def sample_rate(cmd, run, m):
    for o in cmd.outputs:
        rate = cmd.get(o, "ar", "ar:a")
        if rate:
            opus = "opus" in str(cmd.codec(o, "a") or "") or ext(o["url"]) in ("opus", "webm")
            new = "48000" if opus else "44100"
            if rate != new:
                cmd.set(o, "ar", new, ("ar:a",))
                return "changed -ar to %s" % new
    return None


def preset(cmd, run, m):
    for o in cmd.outputs:
        p = cmd.get(o, "preset", "preset:v")
        if p and p not in X264_PRESETS:
            new = closest(p.lower().replace("very_", "very"), X264_PRESETS, 0.6)
            if new:
                cmd.set(o, "preset", new, ("preset:v",))
                return "preset %s instead of %s" % (new, p)
    return None


def movflags(cmd, run, m):
    for o in cmd.outputs:
        flags = cmd.get(o, "movflags")
        if not flags or flags is True:
            continue
        parts = re.split(r"(?=[+-])", flags)
        new = "".join((p[:1] if p[:1] in "+-" else "") +
                      (p.lstrip("+-") if p.lstrip("+-") in MOVFLAGS else
                       closest(p.lstrip("+-"), MOVFLAGS) or p.lstrip("+-")) for p in parts if p)
        if new != flags:
            cmd.set(o, "movflags", new)
            return "-movflags %s instead of %s" % (new, flags)
    return None


def duration_value(cmd, run, m):
    done = []
    for f in cmd.files:
        for o in f["opts"]:
            t = re.match(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s?)?$", o[1] or "")
            if o[0] in ("ss", "t", "to", "sseof", "itsoffset") and t and re.search("[hm]", o[1]):
                total = int(t.group(1) or 0) * 3600 + int(t.group(2) or 0) * 60 + \
                    float(t.group(3) or 0)
                new = "%g" % total
                done.append("-%s %s instead of %s" % (o[0], new, o[1]))
                o[1] = new
    return ", ".join(done) if done else None


def atempo(cmd, run, m):
    done = []

    def fix(segs):
        for s in segs:
            v = re.match(r"^(?:tempo=)?(\d*\.?\d+)$", s["args"])
            if s["name"].strip() == "atempo" and v and 0 < float(v.group(1)) < 0.5:
                rest, chain = float(v.group(1)), []
                while rest < 0.5:
                    chain.append("0.5")
                    rest /= 0.5
                chain.append("%g" % round(rest, 6))
                s["args"] = ",atempo=".join(chain)
                done.append("atempo=" + s["args"])
    cmd.edit_filters(fix)
    return "chained the tempo filter: " + done[0] if done else None


def swap_av(cmd, run, m):
    from ffmpeg_command import filter_names
    video = ("scale", "crop", "pad", "fps", "format", "drawtext", "subtitles", "transpose",
             "hflip", "vflip", "overlay", "setpts", "eq", "rotate", "setsar", "setdar", "yadif")
    audio = ("volume", "atempo", "aresample", "loudnorm", "afade", "asetpts", "highpass",
             "lowpass", "dynaudnorm", "acompressor", "adelay", "aecho", "areverse", "pan")
    for o in cmd.outputs:
        for x in o["opts"]:
            names = filter_names(x[1]) if x[0] in FILTER_OPTS_V + FILTER_OPTS_A and x[1] else []
            if x[0] in FILTER_OPTS_A and names and all(n in video for n in names):
                if cmd.get(o, *FILTER_OPTS_V):
                    return None
                x[0] = "vf"
                return "-vf instead of -af for a video filter"
            if x[0] in FILTER_OPTS_V and names and all(n in audio for n in names):
                if cmd.get(o, *FILTER_OPTS_A):
                    return None
                x[0] = "af"
                return "-af instead of -vf for an audio filter"
    return None


def fit_box(cmd, run, m):
    """Scale to fit before pad, or to fill before crop."""
    want = "pad" if m is not None and "pad" in m.group(0).lower() else "crop"
    done = []

    def fix(segs):
        for i, s in enumerate(segs):
            size = re.match(r"^(?:w=)?(\d+):(?:h=)?(\d+)", s["args"])
            if s["name"].strip() != want or not size or done:
                continue
            w, h = size.groups()
            mode = "decrease" if want == "pad" else "increase"
            if want == "pad" and s["args"] == size.group(0):
                s["args"] += ":(ow-iw)/2:(oh-ih)/2"
            segs.insert(i, {"pre": s["pre"], "name": "scale", "eq": "=", "post": "", "sep": ",",
                            "args": "%s:%s:force_original_aspect_ratio=%s" % (w, h, mode)})
            s["pre"] = ""
            done.append(want)
    cmd.edit_filters(fix)
    return "scale the picture to %s the %s size first" % (
        "fit" if want == "pad" else "fill", want) if done else None


def windows_path(cmd, run, m):
    done = []

    def fix(segs):
        i = 0
        while i < len(segs):
            s = segs[i]
            if s["name"].strip() in ("subtitles", "ass", "movie", "amovie") and \
                    re.match(r"^'?(?:filename=)?'?[A-Za-z]\\*:[\\/]", s["args"]):
                body = re.sub(r"^'?(?:filename=)?'?", "", s["args"])
                opts = re.search(r":(?:force_style|charenc|si|stream_index|original_size|"
                                 r"fontsdir)=.*$", body)
                tail = opts.group(0) if opts else ""
                path = body[:len(body) - len(tail)]
                drive, path = path[0], re.sub(r"^[A-Za-z]\\*:", "", path)
                path = re.sub(r"\\+", "/", path).replace("//", "/").replace("'", "")
                new = "'%s\\:%s'%s" % (drive, path, tail)
                if new != s["args"]:
                    s["args"] = new
                    done.append(new)
            i += 1
    cmd.edit_filters(fix)
    return "wrote the subtitle path the way filters need it: %s" % done[0] if done else None


def split_options(args):
    """Split filter arguments at every colon that is not escaped, even inside quotes.

    Single quotes protect a value from the graph parser only; the option parser that
    runs after it still cuts at the colon.
    """
    return re.split(r"(?<!\\):", args)


def cut_text(graph):
    """The text that drawtext would really draw when a colon cuts it short, or None."""
    for s in split_graph(graph):
        parts = split_options(s["args"])
        for i, part in enumerate(parts[:-1]):
            if s["name"].strip() == "drawtext" and part.startswith("text=") and \
                    not re.match(r"^\w+=", parts[i + 1]):
                return part[5:].strip("'")
    return None


def drawtext_escape(cmd, run, m):
    done = []

    def fix(segs):
        for s in segs:
            if s["name"].strip() != "drawtext":
                continue
            out = []
            for part in split_options(s["args"]):
                if out and out[-1].startswith("text=") and not re.match(r"^[a-z_]+=", part):
                    out[-1] += "\\:" + part
                    done.append("escaped the colon in the text as \\:")
                else:
                    out.append(part)
            out = ["text='%s'" % p[5:] if p.startswith("text=") and "\\:" in p and "'" not in p else p
                   for p in out]
            s["args"] = ":".join(out)
            if m is not None and "Stray" in m.group(0) and "expansion=" not in s["args"]:
                s["args"] += ":expansion=none"
                done.append("added expansion=none so % is printed as it is")
    cmd.edit_filters(fix)
    return ", ".join(sorted(set(done))) if done else None


def to_complex(cmd, run, m):
    for o in cmd.outputs:
        for x in o["opts"]:
            if x[0] in FILTER_OPTS_V and x[1] and re.match(r"^\s*\[\d+:", x[1]):
                x[0] = "filter_complex"
                return "-filter_complex instead of -vf"
    return None


def merge_simple(cmd, run, m):
    """Append -vf to the chain behind the mapped label of -filter_complex."""
    for o in cmd.outputs:
        simple = cmd.get(o, *FILTER_OPTS_V)
        graph = next((x for f in cmd.files for x in f["opts"] if x[0] in FILTER_OPTS_C), None)
        label = next((x for x in o["opts"] if x[0] == "map" and re.match(r"^\[\w+\]$", x[1])), None)
        if simple and graph and label and graph[1].count(label[1]) == 1 and "[vf_out]" not in graph[1]:
            graph[1] += ";%s%s[vf_out]" % (label[1], simple)
            label[1] = "[vf_out]"
            cmd.drop(o, *FILTER_OPTS_V)
            return "moved the -vf filters into -filter_complex"
    return None


def _direct_video(label, run):
    """Input index for a [0:v] style label with a known picture size."""
    f = re.match(r"^\[(\d+)(?::v(?::0)?)?\]$", label)
    if not f or int(f.group(1)) >= len(run.inputs):
        return None
    return next((s for s in run.inputs[int(f.group(1))]["streams"]
                 if s["type"] == "Video" and s.get("w")), None)


def sizes_differ(cmd, run):
    """True when a joining filter gets direct inputs whose sizes differ."""
    for _, _, graph in cmd.graphs():
        for s in split_graph(graph):
            name = s["name"].strip()
            if name in ("concat", "xfade", "hstack", "vstack"):
                found = [_direct_video(x, run) for x in re.findall(r"\[[^\]]*\]", s["pre"])]
                key = {"hstack": ("h",), "vstack": ("w",)}.get(name, ("w", "h"))
                if len({tuple(x[k] for k in key) for x in found if x}) > 1:
                    return True
    return False


def match_inputs(cmd, run, m):
    """Give every input of concat, xfade, hstack or vstack the same size, rate and format."""
    done, blend = [], []

    def fix(segs):
        for i, s in enumerate(segs):
            name = s["name"].strip()
            if name not in ("concat", "xfade", "hstack", "vstack") or done:
                continue
            labels = re.findall(r"\[[^\]]*\]", s["pre"])
            streams = [(k, lab, _direct_video(lab, run)) for k, lab in enumerate(labels)]
            streams = [x for x in streams if x[2]]
            if len(streams) < 2:
                continue
            first = streams[0][2]
            w, h = first["w"] // 2 * 2, first["h"] // 2 * 2
            chains = []
            for k, lab, st in streams:
                if name == "hstack":
                    chain = "scale=-2:%d" % h
                elif name == "vstack":
                    chain = "scale=%d:-2" % w
                else:
                    chain = ("scale={0}:{1}:force_original_aspect_ratio=decrease,"
                             "pad={0}:{1}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={2},format=yuv420p"
                             ).format(w, h, first.get("fps") or "30")
                    if name == "xfade":
                        chain += ",settb=AVTB"
                new = "[in%d]" % len(chains)
                chains.append(lab + chain + new)
                labels[k] = new
            s["pre"] = ";".join(chains) + ";" + "".join(labels)
            done.append("%dx%d" % (w, h))
            blend.append(name == "xfade")
    cmd.edit_filters(fix)
    if any(blend):
        yuv420p(cmd, run, m)              # xfade may hand yuv444p to the encoder
    return "brought all inputs to the size of the first one (%s)" % done[0] if done else None


def silent_track(cmd, run, m):
    """Give concat a silent track for the inputs that have no audio."""
    done = []
    missing = [i for i, x in enumerate(run.inputs)
               if not any(s["type"] == "Audio" for s in x["streams"]) and x.get("duration")]
    state = {"next": len(cmd.inputs)}
    extra = []

    def fix(segs):
        for s in segs:
            if s["name"].strip() != "concat":
                continue
            for i in missing:
                lab = re.search(r"\[%d:a(?::0)?\]" % i, s["pre"])
                if lab:
                    s["pre"] = s["pre"].replace(lab.group(0), "[%d:a]" % state["next"])
                    state["next"] += 1
                    extra.append(run.inputs[i]["duration"])
                    done.append(str(i))
    cmd.edit_filters(fix)
    if not done:
        return None
    at = max(i for i, f in enumerate(cmd.files) if f["kind"] == "input") + 1
    for k, dur in enumerate(extra):
        cmd.files.insert(at + k, {"kind": "input", "url": "anullsrc=r=48000:cl=stereo",
                                  "opts": [["f", "lavfi"], ["t", "%g" % dur]]})
    return "added a silent track for input " + ", ".join(done)


def new_name(cmd, run, m):
    for o in cmd.outputs:
        if any(o["url"] == i["url"] for i in cmd.inputs):
            base, dot, e = o["url"].rpartition(".")
            o["url"] = (base or e) + "_new" + (dot + e if base else "")
            return "wrote to %s instead of the input itself" % o["url"]
    return None


def renamed_option(cmd, run, m):
    done = []
    for f in cmd.files:
        for o in f["opts"]:
            if o[0] == "vsync":
                o[0] = "fps_mode"
                o[1] = {"0": "passthrough", "1": "cfr", "2": "vfr"}.get(o[1], o[1])
                done.append("-fps_mode instead of -vsync")
            elif o[0] == "filter_complex_script":
                o[0] = "/filter_complex"
                done.append("-/filter_complex instead of -filter_complex_script")
            elif o[0] == "filter_script:v":
                o[0] = "/filter:v"
                done.append("-/filter:v instead of -filter_script:v")
    return ", ".join(done) if done else None


def quote_input(cmd, run, m):
    """Join an unquoted input name with spaces: -i my clip.mp4 out.mp4."""
    for i, f in enumerate(cmd.files):
        if f["kind"] == "input" and not ext(f["url"]) and "://" not in f["url"]:
            words, j = [f["url"]], i + 1
            while j < len(cmd.files) and cmd.files[j]["kind"] == "output" and \
                    not cmd.files[j]["opts"]:
                words.append(cmd.files[j]["url"])
                j += 1
                if ext(words[-1]):
                    break
            has_output = any(x["kind"] == "output" for x in cmd.files[j:])
            if len(words) > 1 and ext(words[-1]) and has_output:
                f["url"] = " ".join(words)
                del cmd.files[i + 1:j]
                return "quoted the file name with spaces"
    return None


def add_shortest(cmd, run, m):
    if cmd.outputs and not cmd.get(cmd.outputs[0], "shortest"):
        cmd.outputs[0]["opts"].append(["shortest", None])
        return "added -shortest"
    return None


def drop_stray_backslash(cmd, run, m):
    before = len(cmd.files)
    cmd.files = [f for f in cmd.files if f["url"].strip() not in ("", "\\", "^", "`")]
    return "removed the stray line continuation" if len(cmd.files) != before else None


def quality_option(cmd, run, m):
    """-crf does nothing for hardware encoders; use their own quality option."""
    for o in cmd.outputs:
        v, crf = str(cmd.codec(o, "v") or ""), cmd.get(o, "crf")
        opt = "cq" if v.endswith("_nvenc") else "global_quality" if v.endswith("_qsv") else \
            "qp" if v.endswith("_vaapi") else "q:v" if v == "mpeg4" else None
        if crf and opt:
            cmd.drop(o, "crf")
            cmd.set(o, opt, "4" if v == "mpeg4" else crf)
            return "used -%s, the quality option of %s, instead of -crf" % (opt, v)
    return None
