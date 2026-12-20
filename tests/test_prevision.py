"""Tests des données qui nourrissent la prévision.

Trois points, chacun à l'origine d'une erreur passée ou possible :

- les cotations doivent être vues **telles qu'elles étaient publiées** le jour
  du calcul, faute de quoi la justesse mesurée est flatteuse et fausse ;
- la diffusion des mouvements entre stations doit être comptée exactement ;
- le jour même, incomplet, ne doit jamais servir.
"""
import datetime as dt
import io
import unittest
import zipfile
from unittest import mock

from tests import verifier_isolement

verifier_isolement()

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from carburants import base, diagnostic  # noqa: E402
from carburants.modele import caracteristiques as C  # noqa: E402
from carburants.sources import historique, marche  # noqa: E402


def _jour(texte):
    return pd.Timestamp(texte)


class CotationsTellesQuePubliees(unittest.TestCase):
    """Calendrier de décembre 2026 : le 1er est un mardi."""

    def setUp(self):
        # Une cotation par jour ouvré, de valeur égale au numéro du jour.
        jours = pd.bdate_range("2026-11-23", "2026-12-18")
        self.serie = pd.Series([float(j.day) for j in jours], index=jours)
        self.calendrier = pd.date_range("2026-12-01", "2026-12-16", freq="D")

    def test_petrole_publie_le_mercredi(self):
        vue = C.telle_que_publiee(self.serie, self.calendrier, C.RETARD_PETROLE)
        # Ligne du mardi 8 : calculée le mercredi 9 au matin, avant la
        # publication de l'après-midi. On ne connaît que le mardi 1er.
        self.assertEqual(vue[_jour("2026-12-08")], 1.0)
        # Ligne du mercredi 9 : calculée le jeudi 10, la publication de la
        # veille a livré les cours jusqu'au mardi 8.
        self.assertEqual(vue[_jour("2026-12-09")], 8.0)
        # Samedi 12 (calculé le dimanche) et lundi 14 (calculé le mardi) :
        # toujours le mardi 8, rien n'est paru depuis.
        self.assertEqual(vue[_jour("2026-12-12")], 8.0)
        self.assertEqual(vue[_jour("2026-12-14")], 8.0)
        # Jamais une cotation datée du matin du calcul, ni après.
        ordinaux = pd.Series([float(j.toordinal()) for j in self.serie.index],
                             index=self.serie.index)
        vue = C.telle_que_publiee(ordinaux, self.calendrier, C.RETARD_PETROLE)
        for jour, valeur in vue.items():
            self.assertLess(valeur, (jour + pd.Timedelta(days=1)).toordinal())

    def test_change_publie_chaque_jour(self):
        vue = C.telle_que_publiee(self.serie, self.calendrier, C.RETARD_CHANGE)
        # Vendredi 11, calculé le samedi : le taux du vendredi est paru à 16 h.
        self.assertEqual(vue[_jour("2026-12-11")], 11.0)
        # Dimanche 13, calculé le lundi matin : encore le vendredi.
        self.assertEqual(vue[_jour("2026-12-13")], 11.0)
        # Lundi 14, calculé le mardi : le lundi.
        self.assertEqual(vue[_jour("2026-12-14")], 14.0)

    def test_jour_sans_cotation(self):
        # Le mardi 8 manque (jour férié) : la ligne du mercredi 9 reprend la
        # dernière cotation parue, celle du lundi 7.
        serie = self.serie.drop(_jour("2026-12-08"))
        vue = C.telle_que_publiee(serie, self.calendrier, C.RETARD_PETROLE)
        self.assertEqual(vue[_jour("2026-12-09")], 7.0)


def _archive(stations):
    """Archive annuelle minimale : {id: [(carburant, horodatage, valeur), ...]}."""
    xml = ['<?xml version="1.0" encoding="ISO-8859-1"?><pdv_liste>']
    for ident, releves in stations.items():
        xml.append(f'<pdv id="{ident}" latitude="4400000" longitude="-100000">')
        for nom, maj, valeur in releves:
            xml.append(f'<prix nom="{nom}" id="1" maj="{maj}" valeur="{valeur}"/>')
        xml.append("</pdv>")
    xml.append("</pdv_liste>")
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as z:
        z.writestr("PrixCarburants_annuel_2025.xml", "".join(xml).encode("latin-1"))
    return tampon.getvalue()


class DiffusionDesArchives(unittest.TestCase):
    def test_comptes_calcules_a_la_main(self):
        # Station A : 1,800 le 2 janvier, 1,820 le 5.
        # Station B : 1,700 le 1er, 1,690 le 5, 1,690 de nouveau le 9.
        contenu = _archive({
            "A": [("Gazole", "2025-01-02T08:00:00", "1.800"),
                  ("Gazole", "2025-01-05T08:00:00", "1.820")],
            "B": [("Gazole", "2025-01-01T08:00:00", "1.700"),
                  ("Gazole", "2025-01-05T09:00:00", "1.690"),
                  ("Gazole", "2025-01-09T09:00:00", "1.690")],
        })
        chemin = historique.config.DOSSIER_DONNEES / "archive_essai.zip"
        chemin.write_bytes(contenu)
        with mock.patch.object(historique, "chemin_archive", return_value=chemin):
            _, diffusion = historique.agreger_annee(2025, journal=lambda m: None)
        par_jour = {d: tuple(comptes) for d, c, *comptes in diffusion if c == "Gazole"}
        # Colonnes : (stations, hausses 1 j, baisses 1 j, hausses 7 j, baisses 7 j)
        # 1er janvier : seule B est connue, sans veille.
        self.assertEqual(par_jour["2025-01-01"], (1, 0, 0, 0, 0))
        # 3 janvier : A et B connues, aucune n'a bougé depuis le 2.
        self.assertEqual(par_jour["2025-01-03"], (2, 0, 0, 0, 0))
        # 5 janvier : A monte (1,800 → 1,820), B baisse (1,700 → 1,690). Sept
        # jours plus tôt (29 décembre), aucune n'était connue.
        self.assertEqual(par_jour["2025-01-05"], (2, 1, 1, 0, 0))
        # 9 janvier : B republie le même prix, ce n'est pas un mouvement. Par
        # rapport au 2 janvier, A est plus chère, B moins chère.
        self.assertEqual(par_jour["2025-01-09"], (2, 0, 0, 1, 1))


class TableauDuModele(unittest.TestCase):
    """Base d'essai : 400 jours de gazole, cotations et diffusion inventées."""

    AUJOURDHUI = dt.date(2026, 1, 20)

    @classmethod
    def setUpClass(cls):
        base.initialiser()
        jours = pd.date_range("2024-12-01", "2026-01-20", freq="D")
        with base.connexion() as cx:
            for table in ("prix_national", "marche", "diffusion"):
                cx.execute(f"DELETE FROM {table}")
            for i, jour in enumerate(jours):
                d = jour.date().isoformat()
                cx.execute("INSERT INTO prix_national VALUES (?, 'Gazole', ?, NULL, NULL, 9000)",
                           (d, 1.70 + 0.001 * (i % 30)))
                # 9 000 stations ; 900 hausses et 300 baisses chaque jour, sauf
                # le 15 janvier 2026 (1 800 hausses, aucune baisse).
                hausses, baisses = (1800, 0) if d == "2026-01-15" else (900, 300)
                cx.execute("INSERT INTO diffusion VALUES (?, 'Gazole', 9000, ?, ?, 2000, 1000)",
                           (d, hausses, baisses))
                if jour.weekday() < 5:
                    for indicateur, valeur in (("brent_usd", 70.0 + i % 11), ("eurusd", 1.10),
                                               ("DHOILNYH", 2.30)):
                        cx.execute("INSERT INTO marche VALUES (?, ?, ?)", (d, indicateur, valeur))

    def setUp(self):
        self.t = C.construire("Gazole", 7, aujourdhui=self.AUJOURDHUI)

    def test_le_jour_meme_est_ecarte(self):
        # Le 20 janvier est en base, mais incomplet : la dernière ligne est le 19.
        self.assertEqual(self.t.index[-1], _jour("2026-01-19"))

    def test_diffusion_calculee_a_la_main(self):
        ligne = self.t.loc[_jour("2026-01-16")]
        # Solde du jour : (900 - 300) / 9 000 = 0,0667.
        self.assertAlmostEqual(ligne["dif_1j"], 600 / 9000)
        # Trois jours (14, 15, 16) : 600 + 1 800 + 600 = 3 000, / 9 000.
        self.assertAlmostEqual(ligne["dif_3j"], 3000 / 9000)
        # Sur sept jours : (2 000 - 1 000) / 9 000.
        self.assertAlmostEqual(ligne["dif_large_7j"], 1000 / 9000)
        # Activité : chaque jour 1 200 / 9 000, sauf le 15 (1 800) :
        # (6 × 1 200 + 1 800) / 9 000 = 1.
        self.assertAlmostEqual(ligne["dif_activite_7j"], 1.0)

    def test_debut_janvier_sans_diffusion(self):
        for jour in ("2026-01-01", "2026-01-08"):
            self.assertTrue(self.t.loc[_jour(jour), C.COLONNES_DIFFUSION].isna().all())
        self.assertFalse(self.t.loc[_jour("2026-01-09"), C.COLONNES_DIFFUSION].isna().any())
        # Pour prévoir le 5 janvier, on remplace par la médiane plutôt que de
        # renoncer.
        t = C.construire("Gazole", 7, aujourdhui=dt.date(2026, 1, 6))
        X, _, dates = C.separer(t, pour_entrainement=False)
        self.assertEqual(dates[-1], _jour("2026-01-05"))
        self.assertFalse(X.iloc[-1].isna().any())

    def test_cours_du_brent_tels_que_publies(self):
        # Mercredi 14 janvier 2026, calculé le jeudi 15 : on connaît le cours
        # du mardi 13. Le mardi 13 lui-même, calculé le mercredi matin, ne
        # voit encore que le mardi 6.
        with base.connexion() as cx:
            cours = dict(cx.execute(
                "SELECT date, valeur FROM marche WHERE indicateur = 'brent_usd'").fetchall())
        self.assertEqual(self.t.loc[_jour("2026-01-14"), "brent_usd"], cours["2026-01-13"])
        self.assertEqual(self.t.loc[_jour("2026-01-13"), "brent_usd"], cours["2026-01-06"])

    def test_graphique_aux_dates_reelles(self):
        # Pour le graphique de répercussion, chaque cours reste à sa date, et
        # le jour en base le plus récent est montré.
        t = C.charger_series("Gazole", pour_le_modele=False)
        with base.connexion() as cx:
            cours = dict(cx.execute(
                "SELECT date, valeur FROM marche WHERE indicateur = 'brent_usd'").fetchall())
        self.assertEqual(t.loc[_jour("2026-01-13"), "brent_usd"], cours["2026-01-13"])
        # Samedi 17 : le cours du vendredi 16, reporté.
        self.assertEqual(t.loc[_jour("2026-01-17"), "brent_usd"], cours["2026-01-16"])
        self.assertEqual(t.index[-1], _jour("2026-01-20"))

    def test_aucune_colonne_vide_pour_le_dernier_jour(self):
        X, _, _ = C.separer(self.t, pour_entrainement=False)
        self.assertEqual(list(X.columns), C.COLONNES_CARACTERISTIQUES)
        self.assertFalse(np.isnan(X.iloc[-1].values).any())


class SourcesDeMarche(unittest.TestCase):
    def test_change_pris_a_la_bce_d_abord(self):
        fred = mock.Mock(side_effect=AssertionError("la FRED ne doit pas servir"))
        bce = mock.Mock(return_value=("BCE", [("2026-12-18", 1.17)]))
        with mock.patch.object(marche, "_telecharger_fred", fred), \
             mock.patch.object(marche, "_telecharger_secours", bce):
            self.assertEqual(marche.recuperer_eurusd(), [("2026-12-18", "eurusd", 1.17)])
        self.assertEqual(marche.SOURCE_UTILISEE[marche.config.SERIE_EURUSD], "BCE")

    def test_secours_dans_les_deux_sens(self):
        refus = mock.Mock(side_effect=RuntimeError("403"))
        # Pétrole : la FRED refuse, l'EIA répond.
        eia = mock.Mock(return_value=("EIA", [("2026-12-15", 61.2)]))
        with mock.patch.object(marche, "_telecharger_fred", refus), \
             mock.patch.object(marche, "_telecharger_secours", eia):
            self.assertEqual(marche.recuperer_brent(), [("2026-12-15", "brent_usd", 61.2)])
        # Change : la BCE refuse, la FRED répond.
        fred = mock.Mock(return_value=("FRED", [("2026-12-12", 1.16)]))
        with mock.patch.object(marche, "_telecharger_fred", fred), \
             mock.patch.object(marche, "_telecharger_secours", refus):
            self.assertEqual(marche.recuperer_eurusd(), [("2026-12-12", "eurusd", 1.16)])
        # Les deux refusent : l'erreur de la source principale remonte.
        with mock.patch.object(marche, "_telecharger_fred", mock.Mock(side_effect=ValueError("fred"))), \
             mock.patch.object(marche, "_telecharger_secours", mock.Mock(side_effect=ValueError("bce"))):
            with self.assertRaisesRegex(ValueError, "bce"):
                marche.recuperer_eurusd()


class DiagnosticDeLaDiffusion(unittest.TestCase):
    def test_base_anterieure_a_la_diffusion(self):
        base.initialiser()
        with base.connexion() as cx:
            cx.execute("DELETE FROM diffusion")
            cx.execute("DELETE FROM prix_national")
            cx.execute("INSERT INTO prix_national VALUES ('2025-03-01', 'Gazole', 1.7, NULL, NULL, 9000)")
        self.assertTrue(any("diffusion" in m for m in diagnostic.manques()))
        # Sans diffusion, l'année n'est pas considérée comme importée : la
        # collecte relira son archive.
        self.assertNotIn(2025, base.annees_deja_importees())
        with base.connexion() as cx:
            cx.execute("INSERT INTO diffusion VALUES ('2025-03-01', 'Gazole', 9000, 1, 1, 1, 1)")
        self.assertFalse(any("diffusion" in m for m in diagnostic.manques()))
        self.assertIn(2025, base.annees_deja_importees())


class VariationALaPompe(unittest.TestCase):
    def test_la_journee_en_cours_est_ignoree(self):
        from carburants import variations

        base.initialiser()
        jour = dt.date.today()
        with base.connexion() as cx:
            cx.execute("DELETE FROM prix_national WHERE carburant = 'SP98'")
            # Avant-hier 1,800 ; hier 1,820 ; aujourd'hui, copie d'hier.
            for recul, prix in ((2, 1.80), (1, 1.82), (0, 1.82)):
                cx.execute("INSERT INTO prix_national VALUES (?, 'SP98', ?, NULL, NULL, 9000)",
                           ((jour - dt.timedelta(days=recul)).isoformat(), prix))
        resultat = variations.pompe("SP98")
        self.assertEqual(resultat["date"], (jour - dt.timedelta(days=1)).isoformat())
        self.assertAlmostEqual(resultat["court_cts"], 2.0)


if __name__ == "__main__":
    unittest.main()
