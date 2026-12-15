#!/usr/bin/env python3
"""Simulator wawancara kerja (Bahasa Indonesia): rencana pertanyaan dan penilaian jawaban.

Dua perintah:
  plan   susun daftar pertanyaan dari iklan lowongan dan bank pertanyaan
  score  nilai transkrip jawaban (struktur STAR, durasi, kata pengisi, angka,
         kecocokan dengan iklan, bahasa dan sikap)

Python 3.8+, hanya pustaka standar, tanpa jaringan. Tidak menulis file kecuali
Anda memberi --out.
Kode keluar: 0 = baik, 1 = ada masalah, 2 = input tidak dikenali.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BANK_PATH = os.path.join(HERE, "..", "references", "question_bank.json")

WORDS_PER_MIN = 140.0  # kecepatan bicara bahasa Indonesia yang wajar

STOPWORDS = set("""
yang dan di ke dari untuk dengan atau pada dalam adalah akan juga serta dapat
dapatnya ini itu para oleh sebagai bagi agar sehingga tidak ada atas antara
lebih sangat harus mampu memiliki minimal maksimal diutamakan pengalaman tahun
kemampuan kualifikasi persyaratan tanggung jawab lowongan perusahaan posisi
lulusan pendidikan jurusan usia bekerja kerja bersedia mau mempunyai menguasai
baik baru lain lainnya terkait sesuai setiap seluruh semua bisa memahami
pelamar kandidat kami anda kita saya mereka tim bidang menggunakan melakukan membantu memastikan bersama
""".split())

FILLERS = [r"\be+m+\b", r"\be{2,}\b", r"\bhm+\b", r"\banu\b", r"\bgitu\b", r"\bkayak\b",
           r"\bapa ya\b", r"\bgimana ya\b", r"\bpokoknya\b", r"\bsih\b", r"\btuh\b",
           r"\bsemacam\b", r"\bmaksudnya\b", r"\bkan\b", r"\bdeh\b",
           r"\bdong\b"]
INFORMAL = ["gue", "gua", "lu", "loe", "banget", "nggak", "ngga", "gak", "enggak",
            "udah", "aja", "emang", "bikin", "cuma", "makanya", "nih", "kok", "bro",
            "gimana", "kayak", "ngerjain", "ngobrol", "temen", "sama-sama aja"]
NEGATIVE = r"(toxic|jahat|bodoh|tidak becus|menyebalkan|zalim|dzalim|galak|pelit|parah|payah|licik)"
TARGETS = r"(atasan|bos|manajer|kantor lama|perusahaan lama|dosen|rekan|teman tim|tempat kerja)"

S_MARK = [r"waktu itu", r"saat itu", r"ketika", r"pada saat", r"suatu (hari|kali)", r"di semester",
          r"di proyek", r"di organisasi", r"di kantor", r"tahun lalu", r"kondisinya",
          r"situasinya", r"\bsemester \d", r"\bpernah\b", r"magang"]
T_MARK = [r"tugas saya", r"tanggung jawab saya", r"target", r"ditugaskan", r"diminta",
          r"tujuan(nya)?", r"peran saya", r"saya bertugas", r"saya ditunjuk", r"harus"]
A_MARK = [r"\bsaya (me|mem|men|meng|meny|ber|per|di)\w{3,}", r"langkah (pertama|saya)",
          r"\bkemudian\b", r"\blalu\b", r"\bsetelah itu\b", r"\bsaya (pun )?(putuskan|usulkan|ajak|buat|susun|bagi|hubungi|coba|lakukan)"]
R_MARK = [r"hasilnya", r"akhirnya", r"berhasil", r"alhasil", r"dampaknya", r"sehingga",
          r"\bnaik\b", r"\bturun\b", r"\bpersen\b", r"%", r"\bhemat\b", r"\bmencapai\b",
          r"selesai tepat waktu", r"mendapat(kan)? (penghargaan|nilai)", r"juara"]
LESSON = [r"pelajaran", r"saya belajar", r"yang saya pelajari", r"sejak itu", r"ke depan"]

BEHAVIOR_CUES = r"(pernah|ceritakan|contoh|pengalaman|saat anda|ketika anda|situasi)"
Q_SALARY = r"(gaji|ekspektasi|harapan penghasilan|salary)"
Q_WEAK = r"kelemahan"
Q_MOTIV = r"(mengapa|kenapa).{0,40}(melamar|bergabung|memilih)"
Q_CLOSE = r"(pertanyaan untuk kami|ingin (bertanya|menanyakan)|ada yang ingin ditanyakan)"
Q_START = r"(kapan anda bisa|mulai bekerja|bisa mulai)"
CLICHE_WEAK = r"(perfeksionis|workaholic|terlalu (rajin|bekerja keras|peduli|baik))"


class InputError(Exception):
    pass


def tokens(text):
    return re.findall(r"[a-zA-Z][a-zA-Z\-']+", text.lower())


def stem(w):
    w = w.lower()
    for p in ("meng", "meny", "peng", "peny", "men", "mem", "pen", "pem", "me", "pe", "ber", "ter", "di", "ke", "se"):
        if w.startswith(p) and len(w) - len(p) >= 4:
            w = w[len(p):]
            break
    for s in ("kan", "nya", "lah", "an", "i"):
        if w.endswith(s) and len(w) - len(s) >= 4:
            w = w[:-len(s)]
            break
    return w


def load_bank():
    try:
        with open(BANK_PATH, encoding="utf-8") as f:
            return json.load(f)["questions"]
    except (OSError, ValueError, KeyError) as e:
        raise InputError("Bank pertanyaan tidak terbaca (%s)." % e)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise InputError("Tidak bisa membaca %s: %s" % (path, e))


# ---------------------------------------------------------------- job ad

def parse_jobad(text, company=None, role=None):
    """Ambil perusahaan, posisi, dan istilah kunci dari teks iklan."""
    info = {"company": company, "role": role, "terms": []}
    for line in text.splitlines():
        m = re.match(r"\s*(perusahaan|company)\s*[:\-]\s*(.+)", line, re.I)
        if m and not info["company"]:
            info["company"] = m.group(2).strip()
        m = re.match(r"\s*(posisi|jabatan|role|lowongan)\s*[:\-]\s*(.+)", line, re.I)
        if m and not info["role"]:
            info["role"] = m.group(2).strip()
    bullets = [l for l in text.splitlines() if re.match(r"\s*([-*•]|\d+[.)])\s+", l)]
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
        info["company"] = "perusahaan ini"
    if not info["role"]:
        info["role"] = "posisi ini"
    return info


# ---------------------------------------------------------------- plan

def build_plan(jobad_text, itype, n, company=None, role=None):
    bank = load_bank()
    if itype not in ("umum", "fresh-graduate", "bumn", "cpns"):
        raise InputError("Jenis wawancara tidak dikenal: %s" % itype)
    info = parse_jobad(jobad_text, company, role) if jobad_text else \
        {"company": company or "perusahaan ini", "role": role or "posisi ini", "terms": []}
    pool = [q for q in bank if itype in q["types"]]
    opening = [q for q in pool if q["cat"] == "pembuka"]
    closing = [q for q in pool if q["cat"] == "penutup"]
    middle = [q for q in pool if q["cat"] not in ("pembuka", "penutup")]
    order = ["motivasi", "fresh-graduate", "nilai", "kekuatan", "kelemahan", "konflik", "kerja-sama",
             "tekanan", "inisiatif", "kepemimpinan", "adaptasi", "integritas", "pelayanan",
             "kegagalan", "situasional", "gaji", "logistik"]
    middle.sort(key=lambda q: order.index(q["cat"]) if q["cat"] in order else 99)
    n = max(n, 3)
    questions = []
    for q in opening:
        questions.append(dict(q))
    # satu pertanyaan khusus iklan untuk istilah teratas
    extra = []
    for _, w in info["terms"][:3]:
        extra.append({"id": "iklan-" + w, "cat": "iklan", "star": True,
                      "text": "Iklan menyebut '%s'. Ceritakan pengalaman nyata Anda terkait hal itu: apa situasinya, apa yang Anda lakukan, dan hasilnya." % w,
                      "listen": "Contoh nyata terkait '%s' dengan peran pribadi dan hasil terukur; bila belum punya, cara cepat mempelajarinya." % w,
                      "followups": ["Pada skala berapa Anda mengerjakan '%s' (jumlah, frekuensi, ukuran)?" % w]})
    room = n - len(opening) - len(closing)
    chosen = []
    # berselang-seling: pertanyaan bank dan pertanyaan iklan
    mi, ei = 0, 0
    while len(chosen) < room and (mi < len(middle) or ei < len(extra)):
        if mi < len(middle):
            chosen.append(dict(middle[mi]))
            mi += 1
        if len(chosen) < room and ei < len(extra) and (len(chosen) % 2 == 0):
            chosen.append(extra[ei])
            ei += 1
    questions += chosen + [dict(q) for q in closing]
    for i, q in enumerate(questions, 1):
        q["no"] = i
        for k in ("text", "listen"):
            q[k] = q[k].replace("{company}", info["company"]).replace("{role}", info["role"])
        q["followups"] = [f.replace("{company}", info["company"]).replace("{role}", info["role"])
                          for f in q.get("followups", [])]
    return {"type": itype, "company": info["company"], "role": info["role"],
            "terms": [w for _, w in info["terms"]], "questions": questions}


def plan_markdown(p):
    out = ["# Rencana wawancara: %s di %s" % (p["role"], p["company"]), "",
           "Jenis: **%s**. Istilah kunci dari iklan: %s." % (
               p["type"], ", ".join(p["terms"]) if p["terms"] else "(tidak ada iklan)"), "",
           "Satu pertanyaan sekali. Jangan beri umpan balik sebelum semua selesai.", ""]
    for q in p["questions"]:
        out.append("%d. **[%s]** %s" % (q["no"], q["cat"], q["text"]))
        out.append("   - Didengarkan: %s" % q["listen"])
        for f in q.get("followups", []):
            out.append("   - Lanjutan: %s" % f)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- transcript

Q_PAT = re.compile(r"^\s*(P|Q|Pewawancara|Interviewer|HRD)\s*[:\-]\s*(.*)$", re.I)
A_PAT = re.compile(r"^\s*(K|A|Kandidat|Candidate|Pelamar|Jawaban)\s*[:\-]\s*(.*)$", re.I)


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
        raise InputError("Transkrip tidak dikenali. Gunakan baris 'P: pertanyaan' dan 'K: jawaban' "
                         "(atau Pewawancara:/Kandidat:).")
    return pairs


def count_re(patterns, text):
    return sum(len(re.findall(p, text)) for p in patterns)


def present(patterns, text):
    return any(re.search(p, text) for p in patterns)


def score_answer(q, a, info, cfg):
    ql, al = q.lower(), a.lower()
    words = tokens(a)
    nw = len(words)
    secs = nw / (WORDS_PER_MIN / 60.0)
    behavioral = bool(re.search(BEHAVIOR_CUES, ql)) and not re.search(Q_CLOSE + "|" + Q_SALARY, ql)
    kind = "perilaku" if behavioral else "umum"
    short_ok = bool(re.search(Q_CLOSE + "|" + Q_SALARY + "|" + Q_START, ql))
    findings = []  # (severity, text)

    def add(sev, msg):
        findings.append({"severity": sev, "message": msg})

    if nw == 0:
        return {"question": q, "answer": a, "kind": kind, "words": 0, "seconds": 0, "score": 0,
                "parts": {}, "findings": [{"severity": "tinggi", "message": "Tidak ada jawaban."}]}

    # 1. struktur (30)
    star = {"S": present(S_MARK, al), "T": present(T_MARK, al), "A": present(A_MARK, al),
            "R": present(R_MARK, al) or bool(re.search(r"\d", al))}
    if behavioral:
        got = sum(star.values())
        structure = 30.0 * got / 4
        missing = [{"S": "situasi", "T": "tugas", "A": "tindakan", "R": "hasil"}[k] for k, v in star.items() if not v]
        if missing:
            add("sedang" if got >= 2 else "tinggi", "Struktur STAR belum lengkap, belum ada: %s." % ", ".join(missing))
        if re.search(r"(pelajari|pelajaran)", ql) and not present(LESSON, al):
            add("sedang", "Pertanyaan meminta pelajaran, tetapi jawaban belum menyebutnya.")
        saya = len(re.findall(r"\bsaya\b", al))
        tim = len(re.findall(r"\b(kami|kita|tim)\b", al))
        if tim >= 3 and saya <= 1 or (tim >= 2 * max(saya, 1) and saya < 3 and tim >= 4):
            add("sedang", "Jawaban terlalu banyak 'kami/tim' dan sedikit 'saya': peran pribadi Anda tidak terlihat.")
    else:
        # jawaban umum: ada pokok dan alasan/contoh
        has_reason = short_ok or present([r"karena", r"misalnya", r"contohnya", r"salah satunya", r"sebab", r"alasan", r"pengalaman", r"\d"], al)
        structure = 30.0 if (has_reason and (nw >= 25 or short_ok)) else (18.0 if nw >= 15 else 8.0)
        if not has_reason:
            add("sedang", "Pernyataan tanpa alasan atau contoh; tambahkan 'karena' atau satu contoh nyata.")

    # 2. durasi (15)
    lo, hi = (30, 150) if behavioral else ((4, 60) if short_ok else (12, 90))
    if secs < lo:
        length = 15.0 * max(secs / lo, 0.0)
        add("sedang", "Jawaban terlalu singkat: sekitar %d detik (ideal %d-%d detik)." % (round(secs), lo, hi))
    elif secs > hi:
        length = max(15.0 - (secs - hi) / hi * 15.0, 3.0)
        add("sedang", "Jawaban terlalu panjang: sekitar %d detik (ideal %d-%d detik). Potong ke inti." % (round(secs), lo, hi))
    else:
        length = 15.0

    # 3. kata pengisi (15)
    fill = count_re(FILLERS, al)
    per100 = fill * 100.0 / nw
    filler_score = max(0.0, 15.0 - per100 * 3.0)
    if per100 >= 3:
        add("sedang" if per100 < 6 else "tinggi",
            "Kata pengisi %d kali (%.1f per 100 kata). Ganti dengan jeda satu detik." % (fill, per100))

    # 4. angka dan hasil (15)
    nums = len(re.findall(r"\d+([.,]\d+)?", al))
    res = count_re(R_MARK, al)
    if nums >= 1 and res >= 1:
        numbers = 15.0
    elif nums >= 1 or res >= 2:
        numbers = 10.0
    elif res == 1:
        numbers = 6.0
    else:
        numbers = 0.0
    if behavioral and nums == 0:
        add("sedang", "Tidak ada angka (jumlah orang, persen, rupiah, waktu). Satu angka membuat hasil bisa dipercaya.")

    # 5. relevansi dengan iklan (15)
    rel = None
    if info and info["terms"]:
        stems = set(stem(w) for w in words)
        hits = [w for s, w in info["terms"] if s in stems]
        rel = len(hits)
        relevance = min(15.0, 15.0 * len(hits) / 2.0)  # dua istilah iklan sudah penuh
        if behavioral and not hits:
            add("rendah", "Tidak menyentuh istilah kunci iklan; hubungkan contoh dengan tugas posisi ini.")
    else:
        relevance = None

    # 6. bahasa dan sikap (10)
    informal = [w for w in INFORMAL if re.search(r"\b%s\b" % re.escape(w), al)]
    lang = 10.0 - min(10.0, 2.0 * len(informal))
    if informal:
        add("sedang", "Bahasa terlalu santai untuk wawancara: %s." % ", ".join(sorted(set(informal))[:6]))
    neg = re.search(TARGETS + r".{0,40}" + NEGATIVE + "|" + NEGATIVE + r".{0,40}" + TARGETS, al)
    if neg:
        lang = 0.0
        add("tinggi", "Menjelek-jelekkan pihak lain ('%s'). Pewawancara menilai ini sebagai risiko sikap." % neg.group(0)[:50])

    # aturan khusus per jenis pertanyaan
    if re.search(Q_SALARY, ql):
        if re.search(r"(terserah|ikut (perusahaan|standar|kebijakan)|berapa saja|tidak (masalah|keberatan))", al) and not re.search(r"\d", al):
            add("sedang", "Menjawab 'terserah' tanpa angka melemahkan posisi tawar; sebut rentang dengan alasan.")
        elif not re.search(r"(\d|juta|jt|ribu|rp)", al):
            add("rendah", "Tidak menyebut angka atau rentang gaji.")
    if re.search(Q_WEAK, ql):
        if re.search(CLICHE_WEAK, al):
            add("sedang", "Kelemahan klise ('perfeksionis' dan sejenisnya) terdengar menghindar; pilih kelemahan nyata yang tidak fatal.")
        if not present([r"belajar", r"memperbaiki", r"berlatih", r"upaya", r"mengikuti", r"sedang", r"mencatat", r"menggunakan"], al):
            add("sedang", "Kelemahan disebut tanpa langkah perbaikan.")
    if re.search(Q_MOTIV, ql):
        comp = (info or {}).get("company")
        named = comp and comp != "perusahaan ini" and any(
            w in al for w in tokens(comp) if len(w) > 3 and w not in ("persero", "tbk", "indonesia"))
        if not named and (rel or 0) == 0:
            add("sedang", "Alasan terdengar generik: tidak menyebut perusahaan atau tugas posisinya.")
    if re.search(Q_CLOSE, ql):
        if re.search(r"^\s*(tidak|sudah cukup|cukup|belum ada|tidak ada)\b", al) or "?" not in a:
            add("sedang", "Tidak mengajukan pertanyaan. Siapkan dua pertanyaan tentang peran, tim, atau ukuran keberhasilan.")
        if re.search(r"(cuti|libur|lembur|bonus|gaji|thr)", al):
            add("rendah", "Pertanyaan pertama soal cuti atau uang kurang tepat; tanyakan tentang pekerjaan dulu.")
    if re.search(Q_START, ql) and not re.search(r"(\d|segera|minggu|bulan|hari|januari|februari|maret|april|mei|juni|juli|agustus|september|oktober|november|desember)", al):
        add("rendah", "Tidak menyebut waktu mulai yang jelas.")

    parts = {"struktur": structure, "durasi": length, "kata_pengisi": filler_score,
             "angka_hasil": numbers, "bahasa_sikap": lang}
    maxes = {"struktur": 30.0, "durasi": 15.0, "kata_pengisi": 15.0, "angka_hasil": 15.0, "bahasa_sikap": 10.0}
    if relevance is not None:
        parts["relevansi"] = relevance
        maxes["relevansi"] = 15.0
    # jawaban umum yang bukan perilaku tidak dituntut angka
    if not behavioral:
        maxes.pop("angka_hasil")
        parts.pop("angka_hasil")
    total = round(100.0 * sum(parts.values()) / sum(maxes.values()), 1)
    return {"question": q, "answer": a, "kind": kind, "words": nw, "seconds": round(secs),
            "star": star if behavioral else None, "fillers": fill, "score": total,
            "parts": {k: round(v, 1) for k, v in parts.items()}, "maxes": maxes, "findings": findings}


def band(score):
    if score >= 80:
        return "Cukup siap"
    if score >= 65:
        return "Hampir siap"
    if score >= 50:
        return "Perlu latihan"
    return "Belum siap"


def score_transcript(text, jobad_text=None, company=None, role=None):
    pairs = parse_transcript(text)
    info = parse_jobad(jobad_text, company, role) if jobad_text else (
        {"company": company, "role": role, "terms": []} if company else None)
    answers = [score_answer(q, a, info, {}) for q, a in pairs]
    overall = round(sum(a["score"] for a in answers) / len(answers), 1)
    # cakupan iklan di seluruh sesi
    coverage = None
    if info and info["terms"]:
        stems = set(stem(w) for w in tokens(" ".join(a for _, a in pairs)))
        covered = [w for s, w in info["terms"] if s in stems]
        missed = [w for s, w in info["terms"] if s not in stems]
        coverage = {"covered": covered, "missed": missed,
                    "percent": round(100.0 * len(covered) / len(info["terms"]))}
    high = sum(1 for a in answers for f in a["findings"] if f["severity"] == "tinggi")
    return {"overall": overall, "band": band(overall), "answers": answers, "coverage": coverage,
            "high_findings": high, "questions": len(answers)}


def practice_plan(res):
    """Rencana latihan dari temuan yang paling sering muncul."""
    counts = {}
    for a in res["answers"]:
        for k, v in a["parts"].items():
            m = a["maxes"][k]
            if v < 0.6 * m:
                counts[k] = counts.get(k, 0) + 1
    names = {
        "struktur": "Tulis ulang tiga jawaban perilaku dengan kerangka Situasi-Tugas-Aksi-Hasil, satu kalimat per bagian, lalu ucapkan.",
        "durasi": "Latih jawaban dengan pengatur waktu: perilaku 30 detik sampai 2,5 menit, lainnya 12-90 detik.",
        "kata_pengisi": "Rekam suara Anda, hitung kata pengisi, dan ganti dengan jeda satu detik; ulangi sampai di bawah 3 per 100 kata.",
        "angka_hasil": "Tambahkan satu angka ke setiap cerita: jumlah orang, persen, rupiah, atau hari.",
        "bahasa_sikap": "Ganti kata santai dengan padanan baku; jangan menyebut keburukan atasan atau kantor lama.",
        "relevansi": "Baca ulang iklan dan hubungkan setiap cerita dengan dua tugas yang diminta.",
    }
    ordered = sorted(counts, key=lambda k: -counts[k])
    return [names[k] for k in ordered[:4]]


def score_markdown(res):
    out = ["# Laporan latihan wawancara", "",
           "**Nilai keseluruhan: %s / 100 (%s)**. %d pertanyaan; %d temuan berat." % (
               res["overall"], res["band"], res["questions"], res["high_findings"]),
           "", "Nilai ini hanya ukuran latihan, bukan prediksi hasil seleksi.", ""]
    if res["coverage"]:
        c = res["coverage"]
        out += ["## Kecocokan dengan iklan", "",
                "Istilah iklan yang Anda sebut: %d%%." % c["percent"],
                "- Disebut: %s" % (", ".join(c["covered"]) or "-"),
                "- Belum disebut: %s" % (", ".join(c["missed"]) or "-"), ""]
    out += ["## Per pertanyaan", "", "| No | Pertanyaan | Nilai | Detik | Kata pengisi |", "|---|---|---|---|---|"]
    for i, a in enumerate(res["answers"], 1):
        q = a["question"] if len(a["question"]) < 60 else a["question"][:57] + "..."
        out.append("| %d | %s | %s | %s | %s |" % (i, q, a["score"], a["seconds"], a.get("fillers", 0)))
    out.append("")
    for i, a in enumerate(res["answers"], 1):
        out.append("### %d. %s" % (i, a["question"]))
        out.append("Nilai %s (%s, %d kata, sekitar %d detik)." % (a["score"], a["kind"], a["words"], a["seconds"]))
        if not a["findings"]:
            out.append("- Tidak ada temuan.")
        for f in sorted(a["findings"], key=lambda f: ["tinggi", "sedang", "rendah"].index(f["severity"])):
            out.append("- **%s**: %s" % (f["severity"], f["message"]))
        out.append("")
    plan = practice_plan(res)
    out.append("## Rencana latihan")
    out.append("")
    if plan:
        out += ["%d. %s" % (i, p) for i, p in enumerate(plan, 1)]
    else:
        out.append("Tidak ada bagian di bawah 60%. Ulangi sesi dengan pertanyaan lanjutan yang lebih sulit.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description="Simulator wawancara kerja Bahasa Indonesia")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("plan", help="susun rencana pertanyaan")
    p.add_argument("--jobad", help="berkas teks iklan lowongan")
    p.add_argument("--type", default="umum", help="umum, fresh-graduate, bumn atau cpns")
    p.add_argument("--n", type=int, default=8, help="jumlah pertanyaan (minimal 3)")
    p.add_argument("--company")
    p.add_argument("--role")
    s = sub.add_parser("score", help="nilai transkrip")
    s.add_argument("transcript")
    s.add_argument("--jobad")
    s.add_argument("--company")
    s.add_argument("--role")
    for x in (p, s):
        x.add_argument("--json", action="store_true")
        x.add_argument("--out", help="tulis laporan ke berkas ini")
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
        sys.stderr.write("Kesalahan: %s\n" % e)
        return 2
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
