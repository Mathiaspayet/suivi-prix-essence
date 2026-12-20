"""Tests des adresses web de la page « Préparer un trajet ».

Le calcul lui-même est testé ailleurs (test_optimisation, test_trajet) ; on
vérifie ici ce que la page envoie et reçoit : réglages par défaut, contrôles
de saisie, et message clair quand un service extérieur fait défaut.
"""
import unittest
from unittest import mock

from tests import verifier_isolement

verifier_isolement()

from fastapi.testclient import TestClient  # noqa: E402

from carburants import base, reglages  # noqa: E402
from carburants.trajet import itineraire, optimisation, plan  # noqa: E402
from carburants.web import app as web  # noqa: E402

DEPART = {"nom": "Départ", "lat": 44.2, "lon": -1.2}
ARRIVEE = {"nom": "Arrivée", "lat": 44.8, "lon": -0.6}


class AdressesDuTrajet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.initialiser()
        # Sans « with », le client ne lance pas le démarrage de l'application
        # (planificateur, collecte) : seules les adresses sont exercées.
        cls.client = TestClient(web.application)

    def setUp(self):
        with base.connexion() as cx:
            cx.execute("DELETE FROM reglage WHERE cle LIKE 'vehicule_%' OR cle LIKE 'trajet_%'")

    def test_recherche_de_lieu(self):
        trouve = [{"nom": "Ville", "precision": "Landes", "type": "municipality",
                   "lat": 44.2, "lon": -1.2}]
        with mock.patch.object(itineraire, "chercher_lieu", return_value=trouve):
            r = self.client.get("/api/lieux", params={"q": "vil"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["lieux"], trouve)
        with mock.patch.object(itineraire, "chercher_lieu",
                               side_effect=itineraire.ServiceIndisponible("IGN muet")):
            r = self.client.get("/api/lieux", params={"q": "vil"})
        self.assertEqual(r.status_code, 503)

    def test_reglages_de_la_voiture(self):
        r = self.client.get("/api/vehicule")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["vehicule_reservoir_l"], 60)
        self.assertIn("Gazole", r.json()["carburants"])

        # Virgule décimale acceptée ; clé étrangère ignorée, jamais écrite.
        r = self.client.post("/api/vehicule", json={
            "vehicule_reservoir_l": "55,5", "mot_de_passe_smtp": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(reglages.lire_decimal("vehicule_reservoir_l"), 55.5)
        with base.connexion() as cx:
            self.assertIsNone(cx.execute(
                "SELECT valeur FROM reglage WHERE cle = 'mot_de_passe_smtp'").fetchone())

        for mauvais in ({"vehicule_reservoir_l": "beaucoup"},
                        {"vehicule_reservoir_l": 900},
                        {"vehicule_carburant": "Kérosène"}):
            self.assertEqual(self.client.post("/api/vehicule", json=mauvais).status_code, 400)

    def test_calcul_avec_les_reglages_par_defaut(self):
        reglages.ecrire({"vehicule_reservoir_l": "70"})
        with mock.patch.object(plan, "planifier", return_value={"ok": 1}) as planifier:
            r = self.client.post("/api/trajet", json={
                "depart": DEPART, "arrivee": ARRIVEE, "niveau_depart_l": "12,5",
                "aller_retour": True})
        self.assertEqual(r.status_code, 200)
        args, options = planifier.call_args
        depart, arrivee, carburant, vehicule = args
        self.assertEqual(carburant, "Gazole")
        self.assertEqual(vehicule["reservoir_l"], 70.0)      # réglage enregistré
        self.assertEqual(vehicule["reserve_l"], 8.0)         # valeur par défaut
        self.assertEqual(vehicule["niveau_depart_l"], 12.5)
        self.assertTrue(options["aller_retour"])
        self.assertEqual(options["cout_arret"], 2.0)

    def test_saisies_refusees(self):
        cas = [
            {"depart": DEPART, "arrivee": ARRIVEE},                       # niveau absent
            {"depart": DEPART, "niveau_depart_l": 20},                     # pas d'arrivée
            {"depart": {"lat": 40.4, "lon": -3.7}, "arrivee": ARRIVEE,     # Madrid
             "niveau_depart_l": 20},
            {"depart": DEPART, "arrivee": ARRIVEE, "niveau_depart_l": "plein"},
        ]
        for demande in cas:
            with mock.patch.object(plan, "planifier") as planifier:
                r = self.client.post("/api/trajet", json=demande)
            self.assertEqual(r.status_code, 400, demande)
            planifier.assert_not_called()

    def test_erreurs_traduites_en_clair(self):
        demande = {"depart": DEPART, "arrivee": ARRIVEE, "niveau_depart_l": 3}
        for erreur, code in ((optimisation.TrajetImpossible(), 422),
                             (itineraire.ServiceIndisponible("IGN muet"), 503),
                             (plan.ParametresInvalides("réserve trop grande"), 400)):
            with mock.patch.object(plan, "planifier", side_effect=erreur):
                r = self.client.post("/api/trajet", json=demande)
            self.assertEqual(r.status_code, code)
            self.assertTrue(r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
