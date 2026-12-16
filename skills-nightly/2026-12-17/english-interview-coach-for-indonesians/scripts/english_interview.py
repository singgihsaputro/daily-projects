#!/usr/bin/env python3
"""English interview practice for Indonesian speakers: question plan and answer scoring.

Two commands:
  plan   build a question plan from a job ad and a bank of 20 questions
  score  score a transcript of the candidate's answers: structure (STAR), speaking
         time, fillers and translation pauses, grammar patterns common among
         Indonesian speakers, numbers, job-ad match and professional tone

Python 3.8+, standard library only, no network. Writes nothing unless you pass --out.
Exit codes: 0 = good, 1 = weak session or a severe finding, 2 = input not recognised.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BANK_PATH = os.path.join(HERE, "..", "references", "question_bank.json")

WORDS_PER_MIN = 130.0  # a clear pace for a second-language speaker

STOPWORDS = set("""
the and for with that this from your you our are will have has be to of in on at as an or by is it its
we they their who what which when where while into about over under more most must should would can could
experience years year required requirements responsibilities responsibility skills skill ability able strong
good excellent knowledge work working team role position job candidate candidates company looking seeking
including include etc preferred plus least minimum degree bachelor related relevant using use used make
agreed live ensure support help join across within other also such well new high level
""".split())

EN_FILLERS = [r"\b(?:u+m+|u+h+|e+r+m*|a+h+|e+h+|h+m+|e+m+)\b", r"\byou know\b", r"\bi mean\b",
              r"\bkind of\b", r"\bsort of\b", r"\bbasically\b", r"\bactually\b", r"\bliterally\b",
              r"(?:,\s*like\b|\blike,)", r"(?:^|[.?!]\s+)so\b,?"]
TRANSLATION_PAUSES = [r"\bhow (?:to|do you|can i|should i) say\b", r"\bwhat is it\b", r"\bwhat's the word\b",
                      r"\bhow to explain\b", r"\bin indonesian\b", r"\bin bahasa\b", r"\bhow to call\b"]
INDO_WORDS = set("""
yang dan tidak saya kan gitu banget dong nih sih deh aja terus jadi gak nggak kalau karena kemudian
ya lah ini itu dengan untuk pada dari ke di
""".split())
INDO_FILLERS = set("kan gitu dong nih sih deh aja lah".split())
INFORMAL = ["gonna", "wanna", "gotta", "kinda", "sorta", "yeah", "yep", "nope", "dunno", "ya know", "stuff", "guys",
            "awesome", "cool", "super"]
HEDGES = [r"\bmaybe\b", r"\bi think\b", r"\bi guess\b", r"\ba little bit\b", r"\bkind of\b", r"\bperhaps\b",
          r"\bi hope\b", r"\bjust\b"]
NEGATIVE = r"(toxic|stupid|lazy|useless|terrible|awful|incompetent|idiot|hate|horrible|unfair|worst)"
TARGETS = r"(boss|manager|supervisor|lecturer|colleague|coworker|team ?mate|company|employer|previous job|last job)"
APOLOGY = (r"(?:\b(?:sorry|apologi[sz]e)\b[^.?!]{0,50}\b(?:english|grammar|speaking|mistake)\b|"
           r"\bmy english (?:is )?(?:not good|bad|poor|weak|still learning|not perfect)\b|"
           r"\bforgive my english\b)")

S_MARK = [r"\bwhen i was\b", r"\blast (?:year|month|week|semester)\b", r"\bduring my\b",
          r"\bat (?:my|the) (?:internship|company|university|previous|last)\b", r"\bone time\b", r"\bonce\b",
          r"\bin 20\d\d\b", r"\bback then\b", r"\bat that time\b", r"\bour team was\b", r"\bthe situation\b",
          r"\bin my (?:final|last|previous|internship)\b"]
T_MARK = [r"\bmy (?:task|role|goal|responsibility|job) (?:was|were)\b", r"\bi was (?:asked|responsible|assigned|tasked)\b",
          r"\bthe goal (?:was|is)\b", r"\bi had to\b", r"\bneeded to\b", r"\bi needed\b", r"\bmy part was\b"]
A_MARK = [r"\bi (?:decided|created|built|organi[sz]ed|led|proposed|analy[sz]ed|set up|designed|developed|started|asked|"
          r"called|wrote|implemented|negotiated|talked|checked|planned|reviewed|taught|fixed|trained|arranged|"
          r"prepared|suggested|invited|compared|tested|split|divided|listed|offered|contacted|coordinated)\b",
          r"\bfirst,", r"\bthen,? i\b", r"\bafter that\b", r"\bso i\b"]
R_MARK = [r"\bas a result\b", r"\bresult(?:ed)?\b", r"\bin the end\b", r"\bfinally\b", r"\breduced\b",
          r"\bincreased\b", r"\bimproved\b", r"\bsaved\b", r"\bdelivered\b", r"\bachieved\b", r"\bon time\b",
          r"%", r"\bpercent\b", r"\bwhich led to\b", r"\bwe (?:won|got|finished|completed|launched)\b"]
LESSON = [r"\blearned\b", r"\blesson\b", r"\bsince then\b", r"\bnext time\b", r"\bnow i\b", r"\bfrom that\b"]

BEHAVIOR_CUES = (r"(tell me about a time|describe a time|give (?:me )?an example|have you ever|how did you handle|"
                 r"a time (?:you|when)|a project where|describe a project|biggest (?:mistake|failure)|"
                 r"a mistake you made|difficult .{0,30}problem you solved|explained a technical|something you improved|"
                 r"learn something new)")
Q_SALARY = r"(salary|compensation|pay expectation)"
Q_WEAK = r"weakness"
Q_MOTIV = r"why do you want|why are you interested|why did you apply|why should we hire"
Q_CLOSE = r"(any questions for us|questions for us|do you have any questions)"
Q_START = r"(when could you start|when can you start|notice period|your availability)"
CLICHE_WEAK = r"(perfectionist|workaholic|(?:work|care) too (?:hard|much)|too (?:hard-working|committed|dedicated))"

# (regex, what is wrong, a better version)  --  patterns that Indonesian speakers often carry from Bahasa Indonesia
GRAMMAR = [
    (r"\bi(?: am|'m) agree\b", "'agree' is a verb, no 'am'", "I agree"),
    (r"\bi(?: am|'m) graduated\b|\bi(?: am|'m) graduate (?:from|at|in)\b", "'graduate' is a verb in the past", "I graduated from ..."),
    (r"\bi(?: am|'m) (?:very |so |really )?(?:boring|interesting|exciting|tiring) (?:in|about|with|by|to)\b",
     "-ing describes the thing, -ed describes the person", "I am interested in / bored with ..."),
    (r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|several|many) years? experiences?\b",
     "missing 'of'", "two years of experience"),
    (r"\b(?:informations|advices|knowledges|equipments|feedbacks|softwares|furnitures|peoples|staffs)\b",
     "uncountable or already plural noun", "information, advice, knowledge, equipment, feedback, software, people, staff"),
    (r"\b(?:discuss(?:ed|ing)?|mention(?:ed|ing)?|describ(?:e|ed|ing)) about\b", "no 'about' after this verb", "discuss it / mention it"),
    (r"\bemphasi[sz](?:e|ed|ing) on\b", "no 'on' after 'emphasize'", "emphasize the importance of ..."),
    (r"\b(?:return|revert) back\b", "'back' is already in the verb", "return / revert"),
    (r"\bmore (?:better|easier|faster|cheaper|bigger|smaller|higher|lower|stronger|harder)\b",
     "double comparative", "better, easier, faster"),
    (r"\bsince (?:\d+|one|two|three|four|five|a few|several) (?:years?|months?|weeks?)\b",
     "'since' needs a starting point, 'for' needs a length", "for three years / since 2021"),
    (r"\b(?:good|weak|bad) in\b", "usual collocation is 'at'", "good at ..."),
    (r"\binterested to (?:work|join|learn|be|apply|know)\b", "'interested' takes 'in' + -ing", "interested in working"),
    (r"\bresponsible of\b", "'responsible' takes 'for'", "responsible for"),
    (r"\bmy self\b", "one word", "myself"),
    (r"\bcan able\b|\bable to can\b", "double modal", "can / am able to"),
    (r"\bi already (?:work|study|learn|do|make|handle|finish)\b", "'already' with a present verb", "I have already worked ..."),
    (r"\b(?:he|she) (?:don't|have|do|are|were)\b", "he/she needs a singular verb", "he does not / has / is"),
    (r"\bdifferent with\b", "'different' takes 'from'", "different from"),
    (r"\benjoy to (?:work|learn|do|solve|help)\b", "'enjoy' takes -ing", "enjoy working"),
    (r"\blook(?:ing)? forward to (?:hear|work|join|meet|see|discuss)\b", "'to' here is a preposition, so use -ing",
     "look forward to hearing / working"),
    (r"\bdepends? of\b", "'depend' takes 'on'", "depends on"),
    (r"\b(?:last (?:year|month|week|semester)|when i was|during my (?:internship|studies|study)|at that time)\b"
     r"[^.?!]{0,80}?\bi (?:make|do|go|take|lead|handle|create|help|solve|build|write|join|work|talk|ask|try|decide|get)\b",
     "present tense inside a story about the past", "I made / did / led / handled ..."),
]

STAR_NAMES = {"S": "situation", "T": "task", "A": "action", "R": "result"}


class InputError(Exception):
    pass


def tokens(text):
    return re.findall(r"[a-zA-Z][a-zA-Z\-']*", text.lower())


def stem(w):
    w = w.lower().strip("'-")
    for s in ("ingly", "ing", "ed", "es", "ly", "s"):
        if w.endswith(s) and len(w) - len(s) >= 4:
            return w[:-len(s)]
    return w


def load_bank():
    try:
        with open(BANK_PATH, encoding="utf-8") as f:
            return json.load(f)["questions"]
    except (OSError, ValueError, KeyError) as e:
        raise InputError("The question bank could not be read (%s)." % e)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise InputError("Cannot read %s: %s" % (path, e))


# ---------------------------------------------------------------- job ad

def parse_jobad(text, company=None, role=None):
    info = {"company": company, "role": role, "terms": []}
    for line in text.splitlines():
        m = re.match(r"\s*(company|employer)\s*[:\-]\s*(.+)", line, re.I)
        if m and not info["company"]:
            info["company"] = m.group(2).strip()
        m = re.match(r"\s*(role|position|job title|title)\s*[:\-]\s*(.+)", line, re.I)
        if m and not info["role"]:
            info["role"] = m.group(2).strip()
    bullets = [l for l in text.splitlines() if re.match(r"\s*([-*\u2022]|\d+[.)])\s+", l)]
    source = "\n".join(bullets) if bullets else text
    freq, first = {}, {}
    for i, w in enumerate(tokens(source)):
        if w in STOPWORDS or len(w) < 4:
            continue
        s = stem(w)
        freq[s] = freq.get(s, 0) + 1
        first.setdefault(s, (i, w))
    ranked = sorted(freq, key=lambda s: (-freq[s], first[s][0]))
    info["terms"] = [(s, first[s][1]) for s in ranked[:12]]
    if not info["company"]:
        info["company"] = "this company"
    if not info["role"]:
        info["role"] = "this role"
    return info


# ---------------------------------------------------------------- plan

TYPES = ("general", "fresh-graduate", "remote", "tech")


def build_plan(jobad_text, itype, n, company=None, role=None):
    if itype not in TYPES:
        raise InputError("Unknown interview type: %s (use %s)" % (itype, ", ".join(TYPES)))
    bank = load_bank()
    info = parse_jobad(jobad_text, company, role) if jobad_text else \
        {"company": company or "this company", "role": role or "this role", "terms": []}
    pool = [q for q in bank if itype in q["types"]]
    opening = [q for q in pool if q["cat"] == "opening"]
    closing = [q for q in pool if q["cat"] == "closing"]
    middle = [q for q in pool if q["cat"] not in ("opening", "closing")]
    order = ["motivation", "fresh-graduate", "remote", "strengths", "weakness", "conflict", "teamwork",
             "technical-story", "pressure", "initiative", "adaptability", "failure", "situational", "salary", "logistics"]
    middle.sort(key=lambda q: order.index(q["cat"]) if q["cat"] in order else 99)
    n = max(n, 3)
    extra = []
    for _, w in info["terms"][:3]:
        extra.append({"id": "ad-" + w, "cat": "job-ad", "star": True,
                      "text": "The job ad mentions '%s'. Tell me about a real time you worked with it: the situation, what you did, and the result." % w,
                      "listen": "A real example of '%s' with a personal role and a number; if none, how the candidate would learn it fast." % w,
                      "starters": ["I used %s when ..." % w, "My role was to ..."],
                      "followups": ["How big was the work you did with '%s' (people, files, hours)?" % w]})
    room = n - len(opening) - len(closing)
    chosen, mi, ei = [], 0, 0
    while len(chosen) < room and (mi < len(middle) or ei < len(extra)):
        if mi < len(middle):
            chosen.append(dict(middle[mi]))
            mi += 1
        if len(chosen) < room and ei < len(extra) and len(chosen) % 2 == 0:
            chosen.append(extra[ei])
            ei += 1
    questions = [dict(q) for q in opening] + chosen + [dict(q) for q in closing]

    def fill(s):
        return s.replace("{company}", info["company"]).replace("{role}", info["role"])

    for i, q in enumerate(questions, 1):
        q["no"] = i
        q["text"], q["listen"] = fill(q["text"]), fill(q["listen"])
        q["starters"] = [fill(s) for s in q.get("starters", [])]
        q["followups"] = [fill(f) for f in q.get("followups", [])]
    return {"type": itype, "company": info["company"], "role": info["role"],
            "terms": [w for _, w in info["terms"]], "questions": questions}


def plan_markdown(p):
    out = ["# Interview plan: %s at %s" % (p["role"], p["company"]), "",
           "Type: **%s**. Key terms from the job ad: %s." % (p["type"], ", ".join(p["terms"]) or "(no job ad)"), "",
           "Ask one question at a time. Give no feedback until the end.", ""]
    for q in p["questions"]:
        out.append("%d. **[%s]** %s" % (q["no"], q["cat"], q["text"]))
        out.append("   - Listen for: %s" % q["listen"])
        for s in q.get("starters", []):
            out.append("   - Sentence starter: %s" % s)
        for f in q.get("followups", []):
            out.append("   - Follow-up: %s" % f)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- transcript

Q_PAT = re.compile(r"^\s*(Q|P|Interviewer|HR|Recruiter)\s*[:\-]\s*(.*)$", re.I)
A_PAT = re.compile(r"^\s*(A|C|K|Candidate|Answer|Me)\s*[:\-]\s*(.*)$", re.I)


def parse_transcript(text):
    pairs, cur_q, cur_a, mode = [], None, None, None
    for line in text.splitlines():
        mq, ma = Q_PAT.match(line), A_PAT.match(line)
        if mq:
            if cur_q is not None:
                pairs.append((cur_q.strip(), (cur_a or "").strip()))
            cur_q, cur_a, mode = mq.group(2), None, "q"
        elif ma and cur_q is not None:
            cur_a, mode = ma.group(2), "a"
        elif line.strip() and cur_q is not None:
            if mode == "a":
                cur_a = (cur_a or "") + " " + line.strip()
            else:
                cur_q += " " + line.strip()
    if cur_q is not None:
        pairs.append((cur_q.strip(), (cur_a or "").strip()))
    if not pairs or not any(a for _, a in pairs):
        raise InputError("Transcript not recognised. Use lines 'Q: question' and 'A: answer' "
                         "(or Interviewer:/Candidate:).")
    return pairs


def count_re(patterns, text):
    return sum(len(re.findall(p, text)) for p in patterns)


def present(patterns, text):
    return any(re.search(p, text) for p in patterns)


def grammar_hits(text):
    hits = []
    for pat, problem, fix in GRAMMAR:
        for m in re.finditer(pat, text, re.I):
            hits.append({"found": m.group(0).strip(), "problem": problem, "fix": fix})
    return hits


def score_answer(q, a, info):
    ql, al = q.lower(), a.lower()
    words = tokens(a)
    nw = len(words)
    secs = nw / (WORDS_PER_MIN / 60.0)
    short_ok = bool(re.search(Q_CLOSE + "|" + Q_SALARY + "|" + Q_START, ql))
    behavioral = bool(re.search(BEHAVIOR_CUES, ql)) and not short_ok
    kind = "behavioral" if behavioral else "general"
    findings = []

    def add(sev, msg):
        findings.append({"severity": sev, "message": msg})

    if nw == 0:
        return {"question": q, "answer": a, "kind": kind, "words": 0, "seconds": 0, "score": 0, "parts": {},
                "maxes": {}, "grammar": [], "fillers": 0, "indonesian_words": [],
                "findings": [{"severity": "high", "message": "No answer."}]}

    indo = [w for w in words if w in INDO_WORDS and w not in ("di", "ke", "ini", "itu", "ya", "dan", "dari")]
    indo_ratio = len(indo) / float(nw)

    # 1. structure (25)
    star = {"S": present(S_MARK, al), "T": present(T_MARK, al), "A": present(A_MARK, al),
            "R": present(R_MARK, al) or bool(re.search(r"\d", al))}
    if behavioral:
        got = sum(star.values())
        structure = 25.0 * got / 4
        missing = [STAR_NAMES[k] for k, v in star.items() if not v]
        if missing:
            add("medium" if got >= 2 else "high", "STAR is incomplete; missing: %s." % ", ".join(missing))
        if re.search(r"(learn|lesson)", ql) and not present(LESSON, al):
            add("medium", "The question asks what you learned, but the answer does not say it.")
        i_count = len(re.findall(r"\bi\b", al))
        we_count = len(re.findall(r"\b(?:we|our|us)\b", al))
        if we_count >= 4 and i_count <= 2:
            add("medium", "Too many 'we' and too few 'I': your own part is not visible.")
    else:
        has_reason = short_ok or present([r"\bbecause\b", r"\bfor example\b", r"\bfor instance\b", r"\bsuch as\b",
                                          r"\bone reason\b", r"\bthat is why\b", r"\bso that\b", r"\d"], al)
        structure = 25.0 if (has_reason and (nw >= 25 or short_ok)) else (15.0 if nw >= 15 else 6.0)
        if not has_reason:
            add("medium", "A statement with no reason or example: add 'because ...' or 'for example ...'.")
    first_sentence = re.split(r"(?<=[.?!])\s+", a.strip(), maxsplit=1)[0].lower()
    if re.match(r"^(?:thank you(?: so much)? for (?:the|that|your|asking)|that'?s a (?:good|great|nice) question|"
                r"so,? the question is|okay,? (?:so )?(?:let me|i will|i would like to) (?:answer|explain|tell))", first_sentence):
        add("low", "Skip the opening courtesy and answer in the first sentence.")

    # 2. speaking time (15)
    lo, hi = (30, 150) if behavioral else ((4, 60) if short_ok else (12, 90))
    if secs < lo:
        length = 15.0 * max(secs / lo, 0.0)
        add("medium", "Too short: about %d seconds (aim for %d-%d)." % (round(secs), lo, hi))
    elif secs > hi:
        length = max(15.0 - (secs - hi) / hi * 15.0, 3.0)
        add("medium", "Too long: about %d seconds (aim for %d-%d). Cut to the main point." % (round(secs), lo, hi))
    else:
        length = 15.0

    # 3. fillers and pauses (15)
    en_fill = count_re(EN_FILLERS, al)
    pauses = count_re(TRANSLATION_PAUSES, al)
    in_fill = sum(1 for w in words if w in INDO_FILLERS)
    fill = en_fill + pauses * 2 + in_fill
    per100 = fill * 100.0 / nw
    filler_score = max(0.0, 15.0 - per100 * 3.0)
    if pauses:
        add("medium", "You paused to search for a word in Indonesian ('how to say', 'what is it') %d time(s). "
                      "Use a simpler word you know, or say 'let me put it another way'." % pauses)
    if per100 >= 3:
        add("medium" if per100 < 6 else "high",
            "Fillers: %d (%.1f per 100 words). Replace them with a one-second pause." % (fill, per100))
    if in_fill:
        add("low", "Indonesian particles in an English answer (%s)." % ", ".join(sorted(set(w for w in words if w in INDO_FILLERS))))

    # 4. grammar patterns (15)
    gh = grammar_hits(a)
    g_per100 = len(gh) * 100.0 / nw
    grammar = max(0.0, 15.0 - g_per100 * 3.0)
    for h in gh[:6]:
        add("medium" if len(gh) >= 3 else "low", "'%s': %s. Try: %s." % (h["found"], h["problem"], h["fix"]))
    if indo_ratio >= 0.15:
        add("high", "Large part of the answer is Indonesian (%d words). The interview is in English." % len(indo))
        grammar = 0.0
    elif indo:
        add("low", "Indonesian words in the answer: %s." % ", ".join(sorted(set(indo))[:6]))

    # 5. numbers and results (10, behavioral only)
    nums = len(re.findall(r"\d+(?:[.,]\d+)?", al))
    res = count_re(R_MARK, al)
    numbers = 10.0 if (nums >= 1 and res >= 1) else (7.0 if (nums >= 1 or res >= 2) else (4.0 if res == 1 else 0.0))
    if behavioral and nums == 0:
        add("medium", "No numbers (people, percent, rupiah, days). One number makes the result believable.")

    # 6. job-ad match (10)
    relevance, rel_hits = None, 0
    if info and info["terms"]:
        stems = set(stem(w) for w in words)
        hits = [w for s, w in info["terms"] if s in stems]
        rel_hits = len(hits)
        relevance = min(10.0, 10.0 * len(hits) / 2.0)
        if behavioral and not hits:
            add("low", "Does not touch any key term of the job ad; link the example to this role.")

    # 7. professional tone (10)
    tone = 10.0
    informal = [w for w in INFORMAL if re.search(r"\b%s\b" % re.escape(w), al)]
    if informal:
        tone -= min(4.0, 2.0 * len(informal))
        add("medium", "Too casual for an interview: %s." % ", ".join(informal[:5]))
    hedges = count_re(HEDGES, al)
    if hedges * 100.0 / nw >= 4 and hedges >= 3:
        tone -= 2.0
        add("low", "Many hedges (maybe, I think, just, a little bit): %d. State the point directly." % hedges)
    if re.search(APOLOGY, al):
        tone -= 3.0
        add("medium", "Do not apologise for your English. Speak slowly and rephrase if needed.")
    if len(re.findall(r"\b(?:sir|ma'am|madam)\b", al)) >= 3:
        tone -= 1.0
        add("low", "'Sir' or 'ma'am' is repeated; once is enough.")
    neg = re.search(TARGETS + r".{0,40}" + NEGATIVE + "|" + NEGATIVE + r".{0,40}" + TARGETS, al)
    if neg:
        tone = 0.0
        add("high", "Speaking badly about others ('%s') is read as an attitude risk." % neg.group(0)[:50])
    tone = max(tone, 0.0)

    # run-on sentences
    sents = [s for s in re.split(r"[.?!]+", a) if s.strip()]
    if nw > 50 and len(sents) <= 1:
        add("low", "The transcript has no sentence breaks; add full stops so the structure can be judged.")
    elif sents and max(len(tokens(s)) for s in sents) > 40:
        add("low", "One sentence has more than 40 words. Split it.")

    # rules per question kind
    if re.search(Q_SALARY, ql):
        if re.search(r"(anything|whatever|up to you|any amount|negotiable)", al) and not re.search(r"\d", al):
            add("medium", "'Anything is fine' weakens your position; give a range with a reason.")
        elif not re.search(r"(\d|million|juta|rp|idr|usd|\$)", al):
            add("low", "No figure or range given.")
    if re.search(Q_WEAK, ql):
        if re.search(CLICHE_WEAK, al):
            add("medium", "A cliché weakness (perfectionist, works too hard) sounds evasive; pick a real, non-fatal one.")
        if not re.search(r"(learn|improv|practi[sz]|started|working on|course|\bus(?:e|ing)\b|track|schedule|checklist|timer|\bnow i\b)", al):
            add("medium", "A weakness without a step to improve it.")
    if re.search(Q_MOTIV, ql):
        comp = (info or {}).get("company")
        named = comp and comp != "this company" and any(
            w in al for w in tokens(comp) if len(w) > 3 and w not in ("limited", "company", "corporation"))
        if not named and rel_hits == 0:
            add("medium", "A generic reason: name the company or a duty of the role.")
    if re.search(Q_CLOSE, ql):
        if "?" not in a or re.match(r"^\s*(no|nothing|not really|i don't have|that's all)\b", al):
            add("medium", "No question asked. Prepare two about the role, the team or how success is measured.")
        if re.search(r"\b(vacation|holiday|leave|bonus|salary|overtime)\b", al):
            add("low", "Asking about leave or money first looks unfocused; ask about the work first.")
    if re.search(Q_START, ql) and not re.search(
            r"(\d|immediately|asap|next (?:week|month)|january|february|march|april|may|june|july|august|september|october|november|december)", al):
        add("low", "No clear start date or notice period.")

    parts = {"structure": structure, "speaking_time": length, "fillers": filler_score, "grammar": grammar,
             "tone": tone}
    maxes = {"structure": 25.0, "speaking_time": 15.0, "fillers": 15.0, "grammar": 15.0, "tone": 10.0}
    if behavioral:
        parts["numbers"], maxes["numbers"] = numbers, 10.0
    if relevance is not None:
        parts["job_ad_match"], maxes["job_ad_match"] = relevance, 10.0
    total = round(100.0 * sum(parts.values()) / sum(maxes.values()), 1)
    return {"question": q, "answer": a, "kind": kind, "words": nw, "seconds": round(secs),
            "star": star if behavioral else None, "fillers": fill, "grammar": gh,
            "indonesian_words": sorted(set(indo)), "score": total,
            "parts": {k: round(v, 1) for k, v in parts.items()}, "maxes": maxes, "findings": findings}


def band(score):
    if score >= 80:
        return "Interview ready"
    if score >= 65:
        return "Almost ready"
    if score >= 50:
        return "Needs practice"
    return "Not ready yet"


def score_transcript(text, jobad_text=None, company=None, role=None):
    pairs = parse_transcript(text)
    info = parse_jobad(jobad_text, company, role) if jobad_text else (
        {"company": company, "role": role, "terms": []} if company else None)
    answers = [score_answer(q, a, info) for q, a in pairs]
    overall = round(sum(a["score"] for a in answers) / len(answers), 1)
    coverage = None
    if info and info["terms"]:
        stems = set(stem(w) for w in tokens(" ".join(a for _, a in pairs)))
        covered = [w for s, w in info["terms"] if s in stems]
        missed = [w for s, w in info["terms"] if s not in stems]
        coverage = {"covered": covered, "missed": missed,
                    "percent": round(100.0 * len(covered) / len(info["terms"]))}
    recurring = {}
    for a in answers:
        for h in a["grammar"]:
            key = (h["problem"], h["fix"])
            rec = recurring.setdefault(key, {"problem": h["problem"], "fix": h["fix"], "examples": [], "count": 0})
            rec["count"] += 1
            if h["found"].lower() not in [e.lower() for e in rec["examples"]]:
                rec["examples"].append(h["found"])
    recurring = sorted(recurring.values(), key=lambda r: -r["count"])
    high = sum(1 for a in answers for f in a["findings"] if f["severity"] == "high")
    return {"overall": overall, "band": band(overall), "answers": answers, "coverage": coverage,
            "recurring_grammar": recurring, "high_findings": high, "questions": len(answers)}


def practice_plan(res):
    counts = {}
    for a in res["answers"]:
        for k, v in a["parts"].items():
            if v < 0.6 * a["maxes"][k]:
                counts[k] = counts.get(k, 0) + 1
    names = {
        "structure": "Rewrite three behavioral answers as Situation, Task, Action, Result: one sentence each, then say them aloud.",
        "speaking_time": "Practise with a timer: stories 30 seconds to 2.5 minutes, other answers 12-90 seconds.",
        "fillers": "Record yourself and count the fillers. Replace each one with a one-second pause; get below 3 per 100 words.",
        "grammar": "Take the recurring grammar patterns below and write each correct sentence five times, then use it in a spoken answer.",
        "tone": "Remove casual words, hedges and apologies. Say the point first, calmly, at a steady pace.",
        "numbers": "Add one number to every story: people, percent, rupiah, days.",
        "job_ad_match": "Re-read the job ad and link each story to two duties it names.",
    }
    ordered = sorted(counts, key=lambda k: -counts[k])
    return [names[k] for k in ordered[:4]]


def score_markdown(res):
    out = ["# English interview practice report", "",
           "**Overall: %s / 100 (%s)**. %d questions; %d severe findings." % (
               res["overall"], res["band"], res["questions"], res["high_findings"]),
           "", "The score is a practice measure built from word patterns. It does not predict any hiring decision.", ""]
    if res["coverage"]:
        c = res["coverage"]
        out += ["## Match with the job ad", "", "Job-ad terms you used: %d%%." % c["percent"],
                "- Used: %s" % (", ".join(c["covered"]) or "-"),
                "- Not used: %s" % (", ".join(c["missed"]) or "-"), ""]
    out += ["## Per question", "", "| No | Question | Score | Seconds | Fillers |", "|---|---|---|---|---|"]
    for i, a in enumerate(res["answers"], 1):
        q = a["question"] if len(a["question"]) < 60 else a["question"][:57] + "..."
        out.append("| %d | %s | %s | %s | %s |" % (i, q, a["score"], a["seconds"], a.get("fillers", 0)))
    out.append("")
    if res["recurring_grammar"]:
        out += ["## Grammar patterns to fix", "", "| Found | Problem | Better |", "|---|---|---|"]
        for r in res["recurring_grammar"][:8]:
            out.append("| %s (x%d) | %s | %s |" % ("; ".join("'%s'" % e for e in r["examples"][:3]), r["count"],
                                                   r["problem"], r["fix"]))
        out.append("")
    for i, a in enumerate(res["answers"], 1):
        out.append("### %d. %s" % (i, a["question"]))
        out.append("Score %s (%s, %d words, about %d seconds)." % (a["score"], a["kind"], a["words"], a["seconds"]))
        if not a["findings"]:
            out.append("- No findings.")
        for f in sorted(a["findings"], key=lambda f: ["high", "medium", "low"].index(f["severity"])):
            out.append("- **%s**: %s" % (f["severity"], f["message"]))
        out.append("")
    out += ["## Practice plan", ""]
    plan = practice_plan(res)
    if plan:
        out += ["%d. %s" % (i, p) for i, p in enumerate(plan, 1)]
    else:
        out.append("No area is below 60%. Run another session with harder follow-up questions.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description="English interview practice for Indonesian speakers")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("plan", help="build the question plan")
    p.add_argument("--jobad", help="text file with the job ad")
    p.add_argument("--type", default="general", help="general, fresh-graduate, remote or tech")
    p.add_argument("--n", type=int, default=8, help="number of questions (minimum 3)")
    p.add_argument("--company")
    p.add_argument("--role")
    s = sub.add_parser("score", help="score a transcript")
    s.add_argument("transcript")
    s.add_argument("--jobad")
    s.add_argument("--company")
    s.add_argument("--role")
    for x in (p, s):
        x.add_argument("--json", action="store_true")
        x.add_argument("--out", help="write the report to this file")
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        jobad = read(args.jobad) if args.jobad else None
        if args.cmd == "plan":
            res = build_plan(jobad, args.type, args.n, args.company, args.role)
            text = json.dumps(res, ensure_ascii=False, indent=2) if args.json else plan_markdown(res)
            code = 0
        else:
            res = score_transcript(read(args.transcript), jobad, args.company, args.role)
            text = json.dumps(res, ensure_ascii=False, indent=2) if args.json else score_markdown(res)
            code = 1 if (res["overall"] < 65 or res["high_findings"]) else 0
    except InputError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 2
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
