import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "faraid.py")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import faraid  # noqa: E402


def run(*args):
    argv = [os.path.join(FIX, a) if os.path.exists(os.path.join(FIX, a)) else a for a in args]
    p = subprocess.run([sys.executable, SCRIPT] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True)
    return p.returncode, p.stdout, p.stderr


def shares(data):
    """{heir label: [fractions per person]} for a case given as a dict."""
    res = faraid.analyse(data)
    out = {}
    for p in res["ahli_waris"]:
        out.setdefault(p["ahli_waris"], []).append(p["bagian"])
    return res, out


def codes(res):
    return [c["kode"] for c in res["catatan"]]


class ClassicCases(unittest.TestCase):
    def test_gharrawain_mother_gets_a_third_of_the_rest(self):
        res, s = shares(dict(istri="1", ibu="1", ayah="1"))
        self.assertEqual(s, {"Istri": ["1/4"], "Ibu": ["1/4"], "Ayah": ["1/2"]})
        self.assertIn("gharrawain", codes(res))
        res, s = shares(dict(suami="1", ibu="1", ayah="1"))
        self.assertEqual(s, {"Suami": ["1/2"], "Ibu": ["1/6"], "Ayah": ["1/3"]})

    def test_aul_minbariyah(self):
        res, s = shares(dict(istri="1", anak_perempuan="2", ayah="1", ibu="1"))
        self.assertEqual(res["aul"], "24 menjadi 27")
        self.assertEqual(s["Istri"], ["1/9"])
        self.assertEqual(s["Anak perempuan"], ["8/27", "8/27"])
        self.assertEqual(s["Ayah"], ["4/27"])
        self.assertEqual(s["Ibu"], ["4/27"])

    def test_radd_skips_the_spouse_unless_asked(self):
        res, s = shares(dict(istri="1", anak_perempuan="2", ibu="1"))
        self.assertEqual(s["Istri"], ["1/8"])
        self.assertEqual(s["Anak perempuan"], ["7/20", "7/20"])
        self.assertEqual(s["Ibu"], ["7/40"])
        res, s = shares(dict(suami="1"))
        self.assertEqual(res["sisa_tidak_terbagi"], "1/2")
        self.assertIn("sisa_tidak_terbagi", codes(res))
        res, s = shares(dict(suami="1", radd_pasangan="ya"))
        self.assertEqual(s["Suami"], ["1"])

    def test_siblings_blocked_but_still_reduce_the_mother(self):
        res, s = shares(dict(ayah="1", ibu="1", saudara_laki_kandung="2"))
        self.assertEqual(s, {"Ibu": ["1/6"], "Ayah": ["5/6"]})
        self.assertEqual(res["tidak_mewarisi"][0]["alasan"], "terhalang (mahjub) oleh ayah")

    def test_sisters_with_daughters_and_takmilah(self):
        res, s = shares(dict(anak_perempuan="1", cucu_perempuan="1", saudara_perempuan_kandung="1",
                             saudara_laki_seayah="1"))
        self.assertEqual(s, {"Anak perempuan": ["1/2"], "Cucu perempuan dari anak laki-laki": ["1/6"],
                             "Saudara perempuan kandung": ["1/3"]})
        self.assertIn("saudara perempuan kandung", res["tidak_mewarisi"][0]["alasan"])

    def test_musytarakah_and_akdariyah(self):
        res, s = shares(dict(suami="1", ibu="1", saudara_laki_seibu="1", saudara_perempuan_seibu="1",
                             saudara_laki_kandung="1"))
        self.assertEqual(s["Saudara laki-laki kandung"], ["1/9"])
        self.assertEqual(s["Saudara perempuan seibu"], ["1/9"])
        self.assertIn("musytarakah", res["kasus_khusus"])
        res, s = shares(dict(suami="1", ibu="1", kakek="1", saudara_perempuan_kandung="1"))
        self.assertEqual(s, {"Suami": ["1/3"], "Ibu": ["2/9"], "Kakek (ayah dari ayah)": ["8/27"],
                             "Saudara perempuan kandung": ["4/27"]})
        self.assertEqual(res["asal_masalah"], 27)

    def test_grandfather_with_siblings_zaid_and_muaddah(self):
        res, s = shares(dict(kakek="1", saudara_laki_kandung="3"))
        self.assertEqual(s["Kakek (ayah dari ayah)"], ["1/3"])
        res, s = shares(dict(suami="1", kakek="1", ibu="1", saudara_laki_kandung="3"))
        self.assertEqual(s["Kakek (ayah dari ayah)"], ["1/6"])
        self.assertEqual(s["Saudara laki-laki kandung"], ["1/18"] * 3)
        res, s = shares(dict(kakek="1", saudara_perempuan_kandung="1", saudara_laki_seayah="1"))
        self.assertEqual(s, {"Kakek (ayah dari ayah)": ["2/5"], "Saudara perempuan kandung": ["1/2"],
                             "Saudara laki-laki seayah": ["1/10"]})
        self.assertIn("muaddah", codes(res))


class KhiAndEstate(unittest.TestCase):
    def test_estate_joint_property_debts_and_bequest(self):
        code, out, err = run("keluarga_sutrisno.txt", "--json")
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        self.assertEqual(res["harta"]["harta_waris"], 1552500000)
        money = {p["nama"]: p["rupiah"] for p in res["ahli_waris"]}
        self.assertEqual(money["Sri Wahyuningsih"], 194062500)
        self.assertEqual(money["Agus Prasetyo"], 439875000)
        self.assertEqual(money["Ratna Kusumawati"], 219937500)
        self.assertEqual(sum(money.values()), 1552500000)
        self.assertEqual(res["tidak_mewarisi"][0]["ahli_waris"], "Saudara laki-laki kandung")
        self.assertIn("harta_bersama", codes(res))

    def test_bequest_above_a_third_is_capped(self):
        code, out, err = run("radd_wasiat.txt", "--json")
        self.assertEqual(code, 1)
        res = json.loads(out)
        self.assertEqual(res["harta"]["harta_waris"], 600000000)
        self.assertIn("wasiat_lebih_sepertiga", codes(res))
        code, out, err = run("radd_wasiat.txt", "--wasiat-disetujui", "--json")
        self.assertEqual(json.loads(out)["harta"]["harta_waris"], 500000000)

    def test_khi_replacement_heirs_versus_faraid(self):
        code, out, err = run("khi_pengganti.txt", "--json")
        res = json.loads(out)
        got = {p["nama"]: (p["bagian"], p["rupiah"]) for p in res["ahli_waris"]}
        self.assertEqual(got["Raka"], ("1/5", 476400000))
        self.assertEqual(got["Salsa"], ("1/10", 238200000))
        self.assertEqual(got["Fadli Siregar"], ("3/10", 714600000))
        self.assertIn("pengganti_batas", codes(res))
        self.assertIn("anak_angkat", codes(res))
        code, out, err = run("khi_pengganti.txt", "--hukum", "faraid", "--json")
        res = json.loads(out)
        names = [p["nama"] for p in res["ahli_waris"]]
        self.assertNotIn("Raka", names)
        self.assertEqual({p["nama"]: p["bagian"] for p in res["ahli_waris"]}["Fadli Siregar"], "1/2")

    def test_daughter_blocking_siblings_is_an_option(self):
        res, s = shares(dict(istri="1", anak_perempuan="1", saudara_laki_kandung="1", hukum="khi"))
        self.assertEqual(s["Saudara laki-laki kandung"], ["3/8"])
        self.assertIn("anak_perempuan_saudara", codes(res))
        res, s = shares(dict(istri="1", anak_perempuan="1", saudara_laki_kandung="1", hukum="khi",
                             anak_menghijab_saudara="ya"))
        self.assertEqual(s, {"Istri": ["1/8"], "Anak perempuan": ["7/8"]})


class Cli(unittest.TestCase):
    def test_markdown_report_and_aul(self):
        code, out, err = run("aul_saudari.txt")
        self.assertEqual(code, 0)
        self.assertIn("'aul dari asal masalah 6 menjadi 8", out)
        self.assertIn("| Suami | Hendra Gunawan | 3/8 | 3 | 37,50% | Rp262.500.000 |", out)
        self.assertIn("**Jumlah dibagikan** | | | | | **Rp700.000.000**", out)

    def test_options_without_a_file(self):
        code, out, err = run("--istri", "1", "--anak-laki", "2", "--anak-perempuan", "1", "--harta", "1,2 miliar")
        self.assertEqual(code, 0)
        self.assertIn("Anak laki-laki (2 orang)", out)

    def test_unusable_input_exits_2(self):
        for f in ("tidak_valid.txt", "bukan_kasus.txt", "missing.txt"):
            code, out, err = run(f)
            self.assertEqual(code, 2, f)
            self.assertEqual(out, "")
            self.assertTrue(err.strip())
        code, out, err = run("--istri", "5")
        self.assertEqual(code, 2)
        self.assertIn("at most 4", err)


if __name__ == "__main__":
    unittest.main()
