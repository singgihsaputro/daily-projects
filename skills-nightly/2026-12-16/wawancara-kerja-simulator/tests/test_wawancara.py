import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import wawancara as w  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
SCRIPT = os.path.join(HERE, "..", "scripts", "wawancara.py")


def fx(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


class JobAdTests(unittest.TestCase):
    def test_company_role_terms(self):
        info = w.parse_jobad(fx("jobad.txt"))
        self.assertEqual(info["company"], "PT Nusantara Logistik Mandiri")
        self.assertEqual(info["role"], "Staf Administrasi Gudang")
        words = [t[1] for t in info["terms"]]
        self.assertIn("stok", words)
        self.assertIn("excel", words)
        self.assertNotIn("menggunakan", words)

    def test_stem_matches_variants(self):
        self.assertEqual(w.stem("menyusun"), w.stem("penyusunan"))
        self.assertEqual(w.stem("melaporkan"), w.stem("laporan"))
        self.assertEqual(w.stem("mengelola"), w.stem("pengelolaan"))


class PlanTests(unittest.TestCase):
    def test_plan_starts_and_ends_right(self):
        p = w.build_plan(fx("jobad.txt"), "umum", 8)
        qs = p["questions"]
        self.assertEqual(len(qs), 8)
        self.assertEqual(qs[0]["cat"], "pembuka")
        self.assertEqual(qs[-1]["cat"], "penutup")
        self.assertTrue(any(q["cat"] == "iklan" for q in qs))
        self.assertIn("PT Nusantara Logistik Mandiri", " ".join(q["text"] for q in qs))
        self.assertNotIn("{company}", json.dumps(qs))

    def test_bumn_has_akhlak_cpns_has_asn(self):
        b = w.build_plan(None, "bumn", 12)["questions"]
        c = w.build_plan(None, "cpns", 12)["questions"]
        self.assertTrue(any("AKHLAK" in q["text"] for q in b))
        self.assertTrue(any("ASN" in q["text"] for q in c))
        self.assertFalse(any(q["cat"] == "gaji" for q in b + c))

    def test_fresh_graduate_questions(self):
        f = w.build_plan(None, "fresh-graduate", 14)["questions"]
        self.assertTrue(any(q["cat"] == "fresh-graduate" for q in f))

    def test_unknown_type(self):
        with self.assertRaises(w.InputError):
            w.build_plan(None, "lain", 5)


class ScoreTests(unittest.TestCase):
    def test_good_transcript(self):
        r = w.score_transcript(fx("good.txt"), fx("jobad.txt"))
        self.assertGreaterEqual(r["overall"], 80)
        self.assertEqual(r["high_findings"], 0)
        star = r["answers"][2]["star"]
        self.assertTrue(all(star.values()))

    def test_weak_transcript_findings(self):
        r = w.score_transcript(fx("weak.txt"), fx("jobad.txt"))
        self.assertLess(r["overall"], 50)
        text = json.dumps(r, ensure_ascii=False)
        for needle in ("Kata pengisi", "Menjelek-jelekkan", "terserah", "perfeksionis",
                       "Tidak mengajukan pertanyaan", "STAR", "peran pribadi"):
            self.assertIn(needle, text)
        self.assertEqual(r["coverage"]["percent"], 0)

    def test_speaking_time(self):
        a = w.score_answer("Ceritakan pengalaman Anda.", " ".join(["kata"] * 70), None, {})
        self.assertEqual(a["seconds"], 30)

    def test_filler_rate(self):
        a = w.score_answer("Apa kelebihan Anda?", "Eee saya teliti karena anu saya terbiasa gitu mengecek dua kali.", None, {})
        self.assertEqual(a["fillers"], 3)

    def test_nothing_to_find_on_good_answer(self):
        q = "Ceritakan pengalaman bekerja dalam tim."
        a = ("Saat magang pada semester 6 tugas saya menyusun laporan untuk 12 cabang. Saya membagi cabang menjadi tiga "
             "kelompok, lalu saya menghubungi setiap penanggung jawab setiap hari. Hasilnya laporan selesai 2 hari lebih cepat "
             "dan kesalahan turun 30 persen. Pelajaran saya, kejelasan pembagian kerja menghemat waktu semua orang " +
             "karena setiap orang tahu bagian masing-masing dan kami bisa saling mengecek hasil dengan lebih cepat. "
             "Sejak itu saya selalu membuat daftar pembagian tugas tertulis di awal setiap proyek bersama anggota tim lain.")
        r = w.score_answer(q, a, None, {})
        self.assertEqual(r["findings"], [])

    def test_empty_answer_scores_zero(self):
        r = w.score_transcript("P: Apakah ada pertanyaan?\nK: Ya, bagaimana ukuran keberhasilan peran ini?\nP: Mengapa Anda melamar?\nK:\n")
        self.assertEqual(r["answers"][1]["score"], 0)

    def test_not_transcript(self):
        with self.assertRaises(w.InputError):
            w.score_transcript(fx("not_transcript.txt"))


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True)

    def test_exit_codes(self):
        ok = self.run_cli("score", os.path.join(FIX, "good.txt"), "--jobad", os.path.join(FIX, "jobad.txt"))
        bad = self.run_cli("score", os.path.join(FIX, "weak.txt"), "--jobad", os.path.join(FIX, "jobad.txt"))
        junk = self.run_cli("score", os.path.join(FIX, "not_transcript.txt"))
        missing = self.run_cli("score", os.path.join(FIX, "nope.txt"))
        self.assertEqual(ok.returncode, 0, ok.stdout)
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(junk.returncode, 2)
        self.assertEqual(missing.returncode, 2)
        self.assertNotIn("Traceback", junk.stderr + missing.stderr)

    def test_json_output(self):
        r = self.run_cli("plan", "--type", "cpns", "--n", "6", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len(json.loads(r.stdout)["questions"]), 6)


if __name__ == "__main__":
    unittest.main()
