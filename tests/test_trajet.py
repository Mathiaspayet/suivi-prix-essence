"""Itinéraire, stations du chemin et assemblage du plan, sans réseau.

Le trajet d'essai est une ligne droite vers le nord, de (44,0 ; −1,0) à
(44,5 ; −1,0) : environ 55,6 km, dont la première moitié sur une route
ordinaire à 60 km/h et la seconde sur une autoroute à 120 km/h. En roulant
vers le nord, l'est est à droite.
"""
from tests import verifier_isolement

import datetime as dt
import unittest
from unittest import mock

import httpx
import numpy as np

from carburants import base
from carburants.trajet import couloir, itineraire, plan


def setUpModule():
    verifier_isolement()


def reponse_ign(sens_nord=True):
    """Réponse au format de l'IGN pour le trajet d'essai (ou son retour)."""
    route = [[-1.0, 44.0 + i * 0.025] for i in range(11)]
    autoroute = [[-1.0, 44.25 + i * 0.025] for i in range(11)]
    etapes = [
        {"geometry": {"coordinates": route}, "attributes": {"name": "RTE DE TEST"},
         "distance": 27.8, "duration": 27.8},          # 60 km/h
        {"geometry": {"coordinates": autoroute}, "attributes": {"name": "Autoroute des Essais"},
         "distance": 27.8, "duration": 13.9},          # 120 km/h
    ]
    if not sens_nord:
        etapes = [
            {**e, "geometry": {"coordinates": list(reversed(e["geometry"]["coordinates"]))}}
            for e in reversed(etapes)
        ]
    return {"distance": 55.6, "duration": 41.7, "portions": [{"steps": etapes}]}


class LectureDeLItineraire(unittest.TestCase):
    def test_troncons_vitesse_et_nom(self):
        it = itineraire.lire_reponse(reponse_ign())
        self.assertEqual(len(it.points), 21)
        # Les distances de chaque étape sont recalées sur celles de l'IGN.
        self.assertAlmostEqual(it.cumul_km[-1], 55.6, places=6)
        self.assertAlmostEqual(it.cumul_km[10], 27.8, places=6)
        self.assertFalse(it.rapide[:10].any())
        self.assertTrue(it.rapide[10:].all())
        self.assertTrue(it.autoroute[10:].all())
        self.assertAlmostEqual(it.km_sur_voie_rapide(), 27.8, places=6)

    def test_point_a(self):
        it = itineraire.lire_reponse(reponse_ign())
        lat, lon = it.point_a(27.8)
        self.assertAlmostEqual(lat, 44.25, places=6)
        self.assertEqual(it.point_a(-5), (44.0, -1.0))

    def test_reponse_inattendue(self):
        with self.assertRaises(itineraire.ServiceIndisponible):
            itineraire.lire_reponse({"erreur": "?"})


class StationsDuCouloir(unittest.TestCase):
    def setUp(self):
        self.it = itineraire.lire_reponse(reponse_ign())

    def test_position_ecart_et_cote(self):
        # Station à l'est (à droite) de la route, à la latitude 44,10 :
        # 0,1° de latitude = 11,06 km, mis à l'échelle de l'IGN (27,8 km
        # pour 0,25°) : 11,12 km. Écart : 0,005° de longitude à 44,1° de
        # latitude, soit 0,005 × 111,32 × cos(44,1°) = 0,40 km.
        p = couloir.projeter(self.it, [44.10], [-0.995], ecart_maxi_km=2)[0]
        self.assertAlmostEqual(p.position_km, 11.12, places=1)
        self.assertAlmostEqual(p.ecart_km, 0.40, places=2)
        self.assertTrue(p.a_droite)
        p = couloir.projeter(self.it, [44.10], [-1.005], ecart_maxi_km=2)[0]
        self.assertFalse(p.a_droite)

    def test_trop_loin(self):
        self.assertIsNone(couloir.projeter(self.it, [44.2], [-0.9], ecart_maxi_km=2)[0])

    def test_aire_d_autoroute_du_bon_cote(self):
        droite, gauche = couloir.projeter(self.it, [44.40, 44.40], [-0.996, -1.004], 2)
        self.assertEqual(couloir.accessibilite(self.it, droite, True), (True, 0.5, True))
        self.assertFalse(couloir.accessibilite(self.it, gauche, True)[0])

    def test_aire_d_autoroute_hors_autoroute(self):
        # Une station d'autoroute qui borde la route ordinaire n'est pas
        # desservie par elle.
        p = couloir.projeter(self.it, [44.10], [-0.996], 2)[0]
        self.assertFalse(couloir.accessibilite(self.it, p, True)[0])

    def test_station_ordinaire_detour_estime(self):
        p = couloir.projeter(self.it, [44.10], [-0.995], 2)[0]
        accessible, detour, exact = couloir.accessibilite(self.it, p, False)
        self.assertTrue(accessible)
        self.assertFalse(exact)
        self.assertAlmostEqual(detour, 2 * p.ecart_km * 1.3, places=6)

    def test_au_retour_les_cotes_s_inversent(self):
        retour = itineraire.lire_reponse(reponse_ign(sens_nord=False))
        droite = couloir.projeter(retour, [44.40], [-1.004], 2)[0]
        self.assertTrue(droite.a_droite)
        self.assertTrue(couloir.accessibilite(retour, droite, True)[0])


class Consommation(unittest.TestCase):
    def test_selon_la_vitesse(self):
        # 27,8 km à 5 L/100 puis 27,8 km à 7 L/100 : 1,39 + 1,946 = 3,336 L.
        it = itineraire.lire_reponse(reponse_ign())
        c = plan.Consommation([it], conso_route=5.0, conso_voie_rapide=7.0)
        self.assertAlmostEqual(c.total_litres, 3.336, places=6)
        self.assertAlmostEqual(c.a(27.8), 1.39, places=6)

    def test_aller_retour_et_kilometres_sur_place(self):
        # Aller et retour : 2 × 3,336 L, plus 20 km sur place à 5 L/100 (1 L).
        aller = itineraire.lire_reponse(reponse_ign())
        retour = itineraire.lire_reponse(reponse_ign(sens_nord=False))
        c = plan.Consommation([aller, retour], 5.0, 7.0, km_sur_place=20)
        self.assertAlmostEqual(c.total_litres, 2 * 3.336 + 1.0, places=6)
        self.assertAlmostEqual(c.total_km, 2 * 55.6 + 20, places=6)
        self.assertEqual(len(c.departs_km), 2)
        self.assertAlmostEqual(c.departs_km[0], 0.0)
        self.assertAlmostEqual(c.departs_km[1], 75.6)


STATIONS_ESSAI = [
    # id, ville, enseigne, lat, lon, sur_autoroute, prix
    ("1", "Départville", "Alpha", 44.001, -0.999, 0, 1.900),   # au départ, à droite
    ("2", "Milieuville", "Bêta", 44.100, -0.995, 0, 1.800),    # sur la route
    ("3", "Aire Est", "Gamma", 44.400, -0.996, 1, 1.950),      # aire, bon côté à l'aller
    ("4", "Aire Ouest", "Delta", 44.400, -1.004, 1, 1.700),    # aire, côté retour
    ("5", "Loinville", "Epsilon", 44.200, -0.900, 0, 1.500),   # trop loin
    ("6", "Arrivéeville", "Zêta", 44.499, -0.999, 0, 1.850),   # à l'arrivée
]


class AssemblageDuPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.initialiser()
        aujourdhui = dt.date.today().isoformat()
        with base.connexion() as cx:
            cx.execute("DELETE FROM station")
            cx.execute("DELETE FROM prix_station")
            for ident, ville, enseigne, lat, lon, autoroute, prix in STATIONS_ESSAI:
                cx.execute(
                    """INSERT INTO station (id, adresse, ville, code_postal, latitude, longitude,
                                            sur_autoroute, enseigne, maj)
                       VALUES (?, '', ?, '00000', ?, ?, ?, ?, ?)""",
                    (ident, ville, lat, lon, autoroute, enseigne, aujourdhui))
                cx.execute("INSERT INTO prix_station VALUES (?, ?, 'Gazole', ?)",
                           (aujourdhui, ident, prix))

    def _planifier(self, **options):
        def calculer(a, b, eviter=False):
            return itineraire.lire_reponse(reponse_ign(sens_nord=a[0] < b[0]))
        vehicule = dict(reservoir_l=50, reserve_l=5, conso_route=5.0,
                        conso_voie_rapide=7.0, niveau_depart_l=options.pop("niveau", 4.0))
        with mock.patch.object(itineraire, "calculer", side_effect=calculer), \
             mock.patch.object(itineraire, "distance_via", return_value=(10.6, 12.0)), \
             mock.patch.object(itineraire, "distance_directe", return_value=(10.0, 10.0)), \
             mock.patch.object(plan, "prix_en_direct",
                               side_effect=httpx.ConnectError("hors ligne")):
            return plan.planifier(
                {"nom": "Départ", "lat": 44.0, "lon": -1.0},
                {"nom": "Arrivée", "lat": 44.5, "lon": -1.0},
                "Gazole", vehicule, **options)

    def test_aller_simple(self):
        r = self._planifier()
        # Les stations retenues comme candidates : ni la lointaine (5), ni
        # l'aire du mauvais côté (4).
        ids = {s["id"] for s in r["stations"]}
        self.assertEqual(ids, {"1", "2", "3", "6"})
        # Le restant vaut le prix le plus bas à 10 km de l'arrivée : Zêta, 1,85.
        self.assertAlmostEqual(r["valeur_fin"], 1.85)
        # Avec 4 L au départ, sous la réserve, il faut s'arrêter. Bêta (1,80)
        # est la moins chère accessible : le plan y passe.
        self.assertIn("2", [a["id"] for a in r["plan"]["arrets"]])
        # Le détour de Bêta a été mesuré : 10,6 − 10,0 = 0,6 km, 2 minutes.
        beta = next(a for a in r["plan"]["arrets"] if a["id"] == "2")
        self.assertAlmostEqual(beta["detour_km"], 0.6)
        self.assertEqual(beta["detour_min"], 2.0)
        self.assertIn("Prix en direct indisponibles", " ".join(r["avertissements"]))
        self.assertEqual(r["trajet"]["distance_km"], 55.6)
        self.assertTrue(r["conseil"])
        # Le profil du réservoir ne descend jamais sous zéro.
        self.assertGreaterEqual(min(p["niveau"] for p in r["profil"]), 0)

    def test_aller_retour_ouvre_l_aire_d_en_face(self):
        r = self._planifier(aller_retour=True, niveau=40.0, valeur_fin=1.90, cout_arret=0.0)
        sens = {(s["id"], s["sens"]) for s in r["stations"]}
        self.assertIn(("4", "retour"), sens)
        self.assertNotIn(("4", "aller"), sens)
        self.assertNotIn(("3", "retour"), sens)
        # Delta (1,70) est la moins chère et le restant vaut 1,90 : on y
        # remplit au retour.
        arrets = [(a["id"], a["sens"]) for a in r["plan"]["arrets"]]
        self.assertIn(("4", "retour"), arrets)

    def test_comparaisons_jamais_meilleures_que_l_optimum(self):
        r = self._planifier(aller_retour=True, niveau=10.0)
        for c in r["comparaisons"]:
            self.assertGreaterEqual(c["gain"], -0.01, c["nom"])

    def test_parametres_absurdes(self):
        with self.assertRaises(plan.ParametresInvalides):
            self._planifier(niveau=80.0)
        with self.assertRaises(plan.ParametresInvalides):
            self._planifier(detour_max_km=100)


if __name__ == "__main__":
    unittest.main()
