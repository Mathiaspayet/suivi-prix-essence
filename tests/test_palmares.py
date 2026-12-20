"""Tests du palmarès reconstitué.

Deux engagements : une prévision réellement rendue n'est jamais remplacée
par une simulation, et l'ancien palmarès, biaisé, est refait sur la même
période.
"""
import datetime as dt
import unittest
from unittest import mock

from tests import verifier_isolement

verifier_isolement()

import pandas as pd  # noqa: E402

from carburants import base, diagnostic  # noqa: E402
from carburants.modele import entrainement, palmares  # noqa: E402

PAQUET_TENDANCE = {
    "methode": "momentum",
    "mesures": {"justesse_momentum": 70.0, "amplitude_mediane_cts": 2.0},
    "calibrateur": None,
}


def _prevision(date, origine, horizon=7):
    return (date, "Gazole", horizon, date, 1.8, 1.82, 70.0, "hausse", "momentum", origine)


class PalmaresReconstitue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.initialiser()
        # 700 jours de gazole qui montent 20 jours puis baissent 10.
        hier = dt.date.today() - dt.timedelta(days=1)
        jours = pd.date_range(end=hier, periods=700, freq="D")
        with base.connexion() as cx:
            for table in ("prix_national", "marche", "diffusion", "prevision"):
                cx.execute(f"DELETE FROM {table}")
            for i, jour in enumerate(jours):
                d = jour.date().isoformat()
                prix = 1.70 + 0.002 * (i % 30 if i % 30 < 20 else 40 - i % 30)
                cx.execute("INSERT INTO prix_national VALUES (?, 'Gazole', ?, NULL, NULL, 9000)",
                           (d, prix))
                cx.execute("INSERT INTO diffusion VALUES (?, 'Gazole', 9000, 900, 300, 2000, 1000)",
                           (d,))
                if jour.weekday() < 5:
                    for indicateur, valeur in (("brent_usd", 70.0 + i % 11), ("eurusd", 1.1),
                                               ("DHOILNYH", 2.3)):
                        cx.execute("INSERT INTO marche VALUES (?, ?, ?)", (d, indicateur, valeur))
        cls.jours = jours

    def setUp(self):
        with base.connexion() as cx:
            cx.execute("DELETE FROM prevision")

    def test_une_prevision_rendue_n_est_pas_remplacee(self):
        rendue = self.jours[-20].date().isoformat()
        base.enregistrer_previsions([_prevision(rendue, "directe")])
        with mock.patch.object(entrainement, "charger", return_value=PAQUET_TENDANCE):
            lignes = palmares.reconstituer("Gazole", 7, nb_mois=2, journal=lambda m: None)
        self.assertGreater(len(lignes), 40)
        dates = {l[0] for l in lignes}
        self.assertNotIn(rendue, dates)
        self.assertTrue(all(l[-1] == palmares.ORIGINE for l in lignes))
        # Rien après le dernier jour complet.
        self.assertLessEqual(max(dates), self.jours[-1].date().isoformat())
        # La règle de tendance : 70 % de hausse après une semaine de hausse.
        self.assertTrue({l[6] for l in lignes} <= {70.0, 30.0})

    def test_ancien_palmares_refait_sur_la_meme_periode(self):
        il_y_a_95_jours = (dt.date.today() - dt.timedelta(days=95)).isoformat()
        hier = (dt.date.today() - dt.timedelta(days=1)).isoformat()
        base.enregistrer_previsions([
            _prevision(il_y_a_95_jours, palmares.ORIGINE_BIAISEE),
            _prevision(hier, "directe"),
        ])
        self.assertEqual(palmares.palmares_biaise(), 1)
        self.assertTrue(any("palmarès" in m for m in diagnostic.manques()))

        with mock.patch.object(palmares, "reconstituer_tout", return_value=0) as refaire:
            palmares.refaire_si_biaise(journal=lambda m: None)
        # 95 jours : quatre mois de 30 jours, arrondi au-dessus.
        self.assertEqual(refaire.call_args.args[0], 4)
        with base.connexion() as cx:
            origines = [l[0] for l in cx.execute("SELECT origine FROM prevision")]
        self.assertEqual(origines, ["directe"])
        self.assertFalse(any("palmarès" in m for m in diagnostic.manques()))

        # Une seconde fois : plus rien à refaire.
        with mock.patch.object(palmares, "reconstituer_tout") as refaire:
            self.assertEqual(palmares.refaire_si_biaise(journal=lambda m: None), 0)
        refaire.assert_not_called()

    def test_le_jour_meme_ne_sert_pas_de_juge(self):
        # Prévisions dont l'échéance tombe hier et aujourd'hui, toutes deux
        # annonçant une hausse depuis 1,60 €. La base contient un prix pour
        # ces deux jours (autour de 1,70 €), mais celui du jour est incomplet.
        hier = (dt.date.today() - dt.timedelta(days=1)).isoformat()
        aujourdhui = dt.date.today().isoformat()
        with base.connexion() as cx:
            cx.execute("""INSERT OR REPLACE INTO prix_national
                          VALUES (?, 'Gazole', 1.70, NULL, NULL, 9000)""", (aujourdhui,))
            for date_cible in (hier, aujourdhui):
                cx.execute("""INSERT INTO prevision (date_calcul, carburant, horizon_jours,
                                  date_cible, prix_actuel, prix_prevu, probabilite_hausse,
                                  sens, methode, origine)
                              VALUES (?, 'Gazole', 7, ?, 1.60, 1.62, 70, 'hausse',
                                      'foret', 'directe')""",
                           ((dt.date.fromisoformat(date_cible) - dt.timedelta(days=7)).isoformat(),
                            date_cible))
        self.assertEqual(base.evaluer_previsions(), 1)
        with base.connexion() as cx:
            juges = dict(cx.execute("SELECT date_cible, sens_correct FROM prevision").fetchall())
        self.assertEqual(juges, {hier: 1, aujourdhui: None})


if __name__ == "__main__":
    unittest.main()
