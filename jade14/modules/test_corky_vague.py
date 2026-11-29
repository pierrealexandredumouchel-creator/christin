# -*- coding: utf-8 -*-
"""Tests de la garde anti-botnet. Lancer : python3 -m unittest modules.test_corky_vague (dans jade14/)."""
import os
import shutil
import tempfile
import unittest

from modules import corky_vague as cv

MOD = ":Moderateur!~Moderateu@Moderateur.users.undernet.org MODE #montreal "
BOTNET = "IM+𝖛𝖆𝖒𝖕𝖎𝖗𝖊+ ⁶⁶⁶ ︵‿ BOTNET ALL AROUND THE WORLD🦇 JE VAIS TOUS VOUS TUER EN SANG"
SIMON = "ici Simon Mathieu , j'suis père pervers de 3 enfants"


class GardeTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.g = cv.Garde({"#montreal", "#kodi"}, lambda n, h: n.casefold() == "alxd",
                          os.path.join(self.d, "preuves"), moi="christine24",
                          limites={"#kodi": 12}, alerte_a="alxd")
        self.t = 1000.0

    def tearDown(self):
        shutil.rmtree(self.d)

    def l(self, ligne, dt=1):
        self.t += dt
        return self.g.ligne(ligne, self.t)

    def op(self, canal):
        self.l(":srv 353 christine24 = %s :@christine24 alxd" % canal)

    def test_profil_clone(self):
        self.assertTrue(cv.profil_clone("Giuseppe", "~wshuv", "14.167.177.191"))
        self.assertTrue(cv.profil_clone("Reginald", "~pgvkj", "194-195-214-40.ip.linodeusercontent.com"))
        self.assertFalse(cv.profil_clone("keller2", "~keller", "lnsm6-montreal02.internet.virginmobile.ca"))
        self.assertFalse(cv.profil_clone("Ghiss", "~kvirc", "bras-base-stjnpq.dsl.bell.ca"))
        self.assertFalse(cv.profil_clone("Simon", "~simon", "1.2.3.4"))

    def test_signature(self):
        self.assertTrue(cv.signature(BOTNET))
        self.assertTrue(cv.signature(SIMON))
        self.assertIsNone(cv.signature("Ben elle aurait du les tuer"))
        self.assertIsNone(cv.signature("𝗕𝗨𝗥𝗚𝗘𝗥 𝗞𝗜𝗡𝗚 en spécial"))

    def test_quarantaine_puis_kickban_quand_op(self):
        self.op("#montreal")
        self.l(":Giuseppe!~wshuv@14.167.177.191 JOIN :#montreal")
        self.assertIn("MODE #montreal -v Giuseppe", self.l(MOD + "+v Giuseppe"))
        out = self.l(":Giuseppe!~wshuv@14.167.177.191 PRIVMSG #montreal :" + BOTNET)
        self.assertIn("MODE #montreal +b *!*@14.167.177.191", out)
        self.assertTrue(any(o.startswith("KICK #montreal Giuseppe") for o in out))
        self.assertIn("MODE #montreal -b *!*@14.167.177.191", self.g.expirations(self.t + cv.BAN_DUREE))

    def test_pas_op_preuves_seulement(self):
        self.l(":Kraig!whahw@201.79.150.211 JOIN :#montreal")
        self.assertEqual([], self.l(MOD + "+v Kraig"))
        out = self.l(":Kraig!whahw@201.79.150.211 PRIVMSG #montreal :" + SIMON)
        self.assertFalse([o for o in out if not o.startswith("PRIVMSG alxd")])
        preuves = os.listdir(os.path.join(self.d, "preuves"))
        self.assertTrue(any(p.startswith("incident-") for p in preuves))
        self.assertEqual([], self.g.expirations(self.t + cv.BAN_DUREE))

    def test_kodi_limite_12(self):
        self.op("#kodi")
        out = self.l(":Chas!kzp@14.224.152.6 JOIN :#kodi")
        self.assertIn("MODE #kodi +l 12", out)
        self.assertIn("MODE #kodi -l", self.g.expirations(self.t + cv.LIMITE_DUREE + 1))

    def test_habitues_et_maitres_jamais_touches(self):
        self.op("#montreal")
        self.l(":keller2!~keller@lnsm6.internet.virginmobile.ca JOIN :#montreal")
        self.assertEqual([], self.l(MOD + "+v keller2"))
        self.assertEqual([], self.l(":alxd!a@alxd.kekistan.faith PRIVMSG #montreal :" + SIMON))

    def test_maitre_qui_voice_rend_connu(self):
        self.op("#montreal")
        self.l(":Zilois!~koza@187.13.243.98 JOIN :#montreal")
        self.l(":alxd!a@alxd.kekistan.faith MODE #montreal +v Zilois")
        self.assertEqual([], self.l(MOD + "+v Zilois"))

    def test_echo_deux_inconnus(self):
        self.op("#montreal")
        txt = "https://exemple.fr/artiste-767-Derniere-ligne-droite-festival"
        self.assertEqual([], self.l(":lane!~lane@a.example.org PRIVMSG #montreal :" + txt))
        out = self.l(":glen!~glen@b.example.org PRIVMSG #montreal :" + txt)
        self.assertEqual(2, len([o for o in out if o.startswith("KICK")]))


if __name__ == "__main__":
    unittest.main()
