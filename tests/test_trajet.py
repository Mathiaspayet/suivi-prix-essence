"""Itinéraire, stations du chemin et assemblage du plan, sans réseau.

Le trajet d'essai est une ligne droite vers le nord, de (44,0 ; −1,0) à
(44,5 ; −1,0) : environ 55,6 km, dont la première moitié sur une route
ordinaire à 60 km/h et la seconde sur une autoroute à 120 km/h. En roulant
vers le nord, l'est est à droite.
"""
from tests import verifier_isolement

import datetime as dt
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import httpx
import numpy as np

from carburants import base
from carburants.trajet import acces, couloir, itineraire, optimisation, plan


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


def geometrie(points):
    """Une ligne au format de l'IGN (longitude d'abord), depuis des (lat, lon)."""
    return {"coordinates": [[lon, lat] for lat, lon in points]}


def reponse_detour(avant, apres, etapes=(), eviter_autoroutes=False, details=False):
    """Réponse de l'IGN pour la mesure d'un détour, entre deux points de la route.

    Le trajet direct fait 10,0 km et 10 min ; celui par la station, 10,6 km
    et 12 min : un crochet vers l'est au milieu de la portion, et retour.
    """
    milieu = ((avant[0] + apres[0]) / 2, (avant[1] + apres[1]) / 2)
    if not etapes:
        return {"distance": 10.0, "duration": 10.0, "geometry": geometrie([avant, milieu, apres]),
                "portions": [{"distance": 10.0, "steps": []}]}
    crochet = (milieu[0], milieu[1] + 0.004)
    return {"distance": 10.6, "duration": 12.0,
            "geometry": geometrie([avant, milieu, crochet, milieu, apres]),
            "portions": [{"distance": 5.3, "steps": []}, {"distance": 5.3, "steps": []}]}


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
             mock.patch.object(itineraire, "reponse", side_effect=reponse_detour), \
             mock.patch.object(itineraire, "accrocher_hors_autoroute", side_effect=lambda p: p), \
             mock.patch.object(itineraire, "localiser_adresse", return_value=None), \
             mock.patch.object(itineraire, "localiser_adresses") as self.localiser_adresses, \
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
        # Les adresses des stations sont cherchées en un seul appel.
        self.localiser_adresses.assert_called_once()
        # Le restant vaut le prix le plus bas à 10 km de l'arrivée : Zêta, 1,85.
        self.assertAlmostEqual(r["valeur_fin"], 1.85)
        # Avec 4 L au départ, sous la réserve, il faut s'arrêter. Bêta (1,80)
        # est la moins chère accessible : le plan y passe.
        self.assertIn("2", [a["id"] for a in r["plan"]["arrets"]])
        # Le détour de Bêta a été mesuré : 10,6 − 10,0 = 0,6 km, 2 minutes.
        beta = next(a for a in r["plan"]["arrets"] if a["id"] == "2")
        self.assertAlmostEqual(beta["detour_km"], 0.6)
        self.assertEqual(beta["detour_min"], 2.0)
        # La page reçoit les deux points de la route qui encadrent Bêta, pour
        # en demander le chemin : 3 km + deux fois l'écart (0,40 km) de part
        # et d'autre du km 11,12, soit les km 7,32 et 14,92.
        self.assertAlmostEqual(beta["acces"]["avant_km"], 11.12 - 3.8, places=1)
        self.assertAlmostEqual(beta["acces"]["apres_km"], 11.12 + 3.8, places=1)
        self.assertEqual(len(beta["acces"]["avant"]), 2)
        self.assertFalse(beta["acces"]["eviter_autoroutes"])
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

    def test_options_et_habitude(self):
        for reglages in (dict(), dict(aller_retour=True, niveau=10.0),
                         dict(aller_retour=True, niveau=40.0, valeur_fin=1.90, cout_arret=0.0)):
            with self.subTest(**reglages):
                r = self._planifier(**reglages)
                # La référence est l'habitude de faire le plein avant de partir,
                # à Alpha, la seule station des cinq premiers kilomètres.
                ref = r["reference"]
                self.assertEqual(ref["nom"], "Plein avant de partir")
                self.assertEqual(ref["arrets"][0]["id"], "1")
                self.assertIsNone(ref["economie"])
                # Une seule option conseillée : celle du plan principal.
                conseillees = [o for o in r["options"] if "conseillee" in o["etiquettes"]]
                self.assertEqual(len(conseillees), 1)
                conseillee = conseillees[0]
                self.assertEqual(conseillee["arrets"], r["plan"]["arrets"])
                self.assertEqual(conseillee["conseil"], r["conseil"])
                # Aucune option, ni l'habitude, ne fait mieux que le plan conseillé
                # selon les réglages (argent et temps confondus) : tous sont
                # recomptés au litre près, et la conseillée est la moins coûteuse.
                for o in r["options"] + [ref]:
                    self.assertGreaterEqual(o["cout_avec_temps"], conseillee["cout_avec_temps"])
                    # L'économie est la différence de carburant avec l'habitude.
                    if o is not ref:
                        self.assertAlmostEqual(
                            o["economie"], ref["cout_carburant"] - o["cout_carburant"], places=2)
                # Le plan conseillé d'abord, puis les autres de la plus rapide
                # à la plus économique : minutes de détour, plus cinq minutes
                # par arrêt.
                self.assertIs(r["options"][0], conseillee)
                ordre = [o["duree_min"] for o in r["options"][1:]]
                self.assertEqual(ordre, sorted(ordre))
                for o in r["options"] + [ref]:
                    self.assertEqual(o["duree_min"], o["detour_min"] + 5 * o["nb_arrets"])
                    # Les minutes et les kilomètres de la carte sont la somme
                    # de ceux du tableau des arrêts, et le montant payé la somme
                    # de la colonne « Payer ».
                    self.assertEqual(o["detour_min"],
                                     sum(a["detour_min_compte"] for a in o["arrets"]))
                    self.assertAlmostEqual(o["detour_km"],
                                           sum(a["detour_km"] for a in o["arrets"]), places=6)
                    self.assertAlmostEqual(o["depense"],
                                           sum(a["cout"] for a in o["arrets"]), places=6)
                self.assertLessEqual(len(r["options"]), plan.OPTIONS_MAX)

    def test_reservoir_plein_pas_d_arret_fictif(self):
        # Réservoir plein au départ : l'habitude ne va pas mettre 0,0 L chez
        # Alpha, et la page ne compte ni arrêt ni détour pour elle.
        r = self._planifier(niveau=50.0)
        self.assertEqual(r["reference"]["arrets"], [])
        self.assertEqual(r["reference"]["detour_km"], 0.0)

    def test_parametres_absurdes(self):
        with self.assertRaises(plan.ParametresInvalides):
            self._planifier(niveau=80.0)
        with self.assertRaises(plan.ParametresInvalides):
            self._planifier(detour_max_km=100)


def station_essai(nom, consomme_avant, prix, detour_km=0.0, detour_min=0.0, mesure=True):
    """Une station vue par le calcul, avec 5 L/100 km sur les détours."""
    infos = {"id": nom, "sens": 0, "km": consomme_avant * 20, "detour_km": detour_km,
             "detour_min": detour_min if mesure else None, "detour_exact": mesure}
    return optimisation.Station(consomme_avant, prix, detour_km * 5 / 100, infos)


def option_essai(nb_arrets, minutes, carburant, nom):
    """Une option toute faite : nb_arrets arrêts, minutes de détour, euros de carburant.

    Le coût avec le temps suit les réglages par défaut : 2 € par arrêt,
    15 € de l'heure de détour (un quart d'euro la minute).
    """
    arrets = [optimisation.Arret(optimisation.Station(k, 1.8, infos={"id": f"{nom}{k}", "sens": 0}),
                                 10.0, 5.0, 15.0, False) for k in range(nb_arrets)]
    p = optimisation.Plan(arrets, 10.0, 0.0, 0.0, 0.0, 0.0)
    return plan._Option(p, nb_arrets, 0.0, minutes, False, carburant,
                        carburant + 2 * nb_arrets + minutes / 4)


class _ConsoEssai:
    """Une consommation régulière : litres = km × L/100 / 100."""
    def __init__(self, total_km, l100):
        self.total_km, self.conso_route, self.l100, self.departs_km = total_km, l100, l100, [0.0]

    @property
    def total_litres(self):
        return self.total_km * self.l100 / 100

    def a(self, km):
        return min(km, self.total_km) * self.l100 / 100


def planifier_essai(candidats, total_km, niveau_depart, valeur_fin, l100=6.0, mesures=None,
                    **reglages):
    """planifier() sur des stations toutes faites.

    Les détours donnés sont mesurés, sauf pour les stations de « mesures » :
    leur détour donné n'est qu'une estimation, et la mesure sur la route
    renvoie mesures[id] — (km, minutes), ou None si le service ne répond pas.
    Renvoie la réponse, et la liste des stations mesurées, dans l'ordre.
    """
    mesures = mesures or {}
    conso = _ConsoEssai(total_km, l100)
    trace = SimpleNamespace(duree_min=60, km_sur_voie_rapide=lambda: 0.0, simplifie=lambda: [])
    stations = [{"id": ident, "sens": 0, "km": km, "km_sens": km, "prix": prix,
                 "detour_km": detour_km,
                 "detour_min": None if ident in mesures else detour_min,
                 "detour_exact": ident not in mesures,
                 "latitude": 44.0, "longitude": -1.0, "sur_autoroute": 0, "ville": ville,
                 "enseigne": "Station", "adresse": "", "ecart_km": detour_km / 2,
                 "voie_rapide": False}
                for ident, ville, km, prix, detour_km, detour_min in candidats]
    vehicule = dict(reservoir_l=50, reserve_l=5, conso_route=l100, conso_voie_rapide=l100,
                    niveau_depart_l=niveau_depart)
    mesurees = []

    def mesurer(itineraires, candidat):
        mesurees.append(candidat["id"])
        return mesures[candidat["id"]]

    with mock.patch.object(itineraire, "calculer", return_value=trace), \
         mock.patch.object(plan, "Consommation", return_value=conso), \
         mock.patch.object(plan, "_stations_de_la_zone", return_value=([], "2026-12-01")), \
         mock.patch.object(plan, "_candidats", return_value=stations), \
         mock.patch.object(acces, "localiser_stations"), \
         mock.patch.object(plan, "_essayer_mesure", side_effect=mesurer):
        r = plan.planifier({"nom": "Départ", "lat": 44.0, "lon": -1.0},
                           {"nom": "Arrivée", "lat": 45.0, "lon": -1.0}, "Gazole", vehicule,
                           valeur_fin=valeur_fin, prix_direct=False, **reglages)
    return (r, mesurees) if mesures else r


class OptionsDeBoutEnBout(unittest.TestCase):
    """Les cas relevés à la relecture, rejoués par planifier()."""

    def test_meme_plan_que_l_habitude_meme_prix(self):
        # Le cas chiffré dans test_rejouer_compte_comme_les_habitudes : une
        # seule station, au km 2,6 ; plan conseillé et habitude y font le même
        # plein. La page ne doit annoncer ni économie ni surcoût.
        r = planifier_essai([("A", "Départville", 2.6, 1.719, 3.0, 4.0)], 362.7, 15.5, 1.781)
        conseillee = r["options"][0]
        self.assertEqual([a["litres"] for a in conseillee["arrets"]],
                         [a["litres"] for a in r["reference"]["arrets"]])
        self.assertEqual(conseillee["economie"], 0.0)
        self.assertTrue(r["conseil"].endswith(
            "C'est exactement votre habitude (plein avant de partir)."))

    def test_habitude_sous_la_reserve_pas_de_reference(self):
        # 8 L au départ, 55 km à 6 L/100 (3,3 L), réserve 5 L. Aucune station
        # près du départ ; la seule est à 3 km de détour, trop loin pour
        # « au fil de la route », qui arriverait avec 4,7 L, sous la réserve.
        # Pas de référence, plutôt qu'une comparaison faussée.
        r = planifier_essai([("B", "Milieuville", 20.0, 1.95, 3.0, 4.0)], 55.0, 8.0, 1.70)
        self.assertIsNone(r["reference"])
        self.assertEqual(r["economies_sur"], "conseillee")
        self.assertEqual(len(r["options"]), 1)
        self.assertIsNone(r["options"][0]["economie"])
        self.assertEqual([a["id"] for a in r["options"][0]["arrets"]], ["B"])

    def test_sans_habitude_economies_sur_le_plan_conseille(self):
        # Pas de station dans les cinq premiers kilomètres, ni sur la route
        # même (à moins d'un kilomètre) : pas d'habitude. 25 L au départ,
        # 600 km à 6 L/100 (36 L), réserve 5 L, restant compté 1,70 €. On
        # passe par C (km 100, 1,80 €, 1,5 km et 2 min de détour) ou par E
        # (km 300, 1,60 €, 12 km et 15 min). E fait gagner sur le carburant,
        # C sur le temps : l'économie de l'une se compte sur l'autre, le plan
        # conseillé.
        r = planifier_essai([("C", "Rapideville", 100.0, 1.80, 1.5, 2.0),
                             ("E", "Econoville", 300.0, 1.60, 12.0, 15.0)],
                            600.0, 25.0, 1.70, cout_arret=2.0, valeur_temps_h=60.0)
        self.assertIsNone(r["reference"])
        conseillee = next(o for o in r["options"] if "conseillee" in o["etiquettes"])
        autre = next(o for o in r["options"] if o is not conseillee)
        self.assertIsNone(conseillee["economie"])
        self.assertAlmostEqual(autre["economie"],
                               conseillee["cout_carburant"] - autre["cout_carburant"], places=2)
        self.assertIn("par rapport au plan conseillé", autre["conseil"])
        # La plus économique l'est vraiment : son économie est positive.
        econome = next(o for o in r["options"] if "economique" in o["etiquettes"])
        self.assertTrue(econome is conseillee or econome["economie"] > 0)

    def test_le_plan_conseille_est_affine_jusqu_au_bout(self):
        # Douze stations S1…S12, de plus en plus chères (1,700 € à 1,810 €),
        # que l'estimation place à 0,5 km de la route : la mesure les trouve à
        # 8 km (16 min), au-delà des 5 km acceptés. Chaque tour de calcul en
        # choisit une, la mesure l'élimine, et le tour suivant passe à la
        # suivante : il faut treize tours. Le plan conseillé doit aller au
        # bout — T, sur la route (1,850 €) — et non s'arrêter après huit tours
        # sur une station dont le détour n'est qu'estimé.
        candidats = [(f"S{k}", f"Ville{k}", 20.0 + 5 * k, round(1.69 + 0.01 * k, 3), 0.5, 0.0)
                     for k in range(1, 13)]
        candidats.append(("T", "Routeville", 3.0, 1.85, 0.0, 0.0))
        mesures = {f"S{k}": (8.0, 16.0) for k in range(1, 13)}
        r, mesurees = planifier_essai(candidats, 300.0, 10.0, 1.90, mesures=mesures)
        self.assertEqual(sorted(mesurees), sorted(mesures))  # chacune une fois
        self.assertEqual([a["id"] for a in r["plan"]["arrets"]], ["T"])
        for o in r["options"]:
            self.assertTrue(all(a["detour_mesure"] for a in o["arrets"]))
        stations = {s["id"]: s for s in r["stations"]}
        self.assertNotIn("S1", stations)  # mesurée à 8 km : hors du détour accepté
        self.assertTrue(stations["T"]["detour_mesure"])

    def test_detour_non_mesure_marque_partout(self):
        # U (km 50, 1,60 €) est retenue, mais le service ne répond pas : son
        # détour reste l'estimation, 0,8 km. Carte d'option, arrêts et liste
        # des stations le disent tous estimé (« ≈ » sur la page).
        r, mesurees = planifier_essai([("U", "Inconnueville", 50.0, 1.60, 0.8, 0.0)],
                                      300.0, 10.0, 1.90, mesures={"U": None})
        self.assertEqual(mesurees, ["U"])
        conseillee = next(o for o in r["options"] if "conseillee" in o["etiquettes"])
        self.assertEqual([a["id"] for a in conseillee["arrets"]], ["U"])
        self.assertTrue(conseillee["detour_estime"])
        self.assertFalse(conseillee["arrets"][0]["detour_mesure"])
        self.assertFalse(r["stations"][0]["detour_mesure"])
        self.assertIn("Certains détours n'ont pu être mesurés", " ".join(r["avertissements"]))

    def test_reglages_a_zero_pas_d_arret_d_arrondi(self):
        # Cas relevé à la relecture : 300 km à 6 L/100 (18 L), 10 L au départ,
        # restant compté 1,85 €. A au km 1 (1,80 €, sur la route), B au km 4
        # (1,80 €, 0,6 km et 1,3 min de détour). Avec 0 € par arrêt et 0 € de
        # l'heure, le calcul au dixième de litre conseillait de mettre 37 L
        # chez A puis de finir le plein chez B : un arrêt de plus, pour un
        # centime gagné sur le papier, perdu une fois recompté au litre près.
        r = planifier_essai([("A", "Départville", 1.0, 1.80, 0.0, 0.0),
                             ("B", "Prèsville", 4.0, 1.80, 0.6, 1.3)],
                            300.0, 10.0, 1.85, cout_arret=0.0, valeur_temps_h=0.0)
        conseillee = next(o for o in r["options"] if "conseillee" in o["etiquettes"])
        self.assertEqual(conseillee["nb_arrets"], 1)
        for o in r["options"] + [r["reference"]]:
            self.assertGreaterEqual(o["cout_avec_temps"], conseillee["cout_avec_temps"])


class OptionsALaMain(unittest.TestCase):
    """Habitude, chiffrage et choix des options, sur des cas calculés à la main."""

    VEHICULE = dict(reservoir_l=50, reserve_l=5, niveau_depart_l=10.0)

    def stations(self):
        # A, au départ (après 0,1 L), 1,90 €/L, 4 km de détour (0,2 L), 6 min
        # mesurées ; B sur la route, après 39 L, 1,80 €/L.
        return [station_essai("A", 0.1, 1.90, detour_km=4.0, detour_min=6.0),
                station_essai("B", 39.0, 1.80)]

    def test_habitude_pas_de_plein_si_l_on_peut_finir(self):
        # Trajet de 42 L. Plein chez A : on y arrive avec 10 − 0,1 = 9,9 L sur
        # la route, 9,8 L à la pompe (moitié du détour), on met 40,2 L
        # (76,38 €) et l'on retrouve la route avec 49,9 L. En B : 49,9 − 38,9
        # = 11,0 L, sous le quart (12,5 L), mais il reste 3 L de trajet :
        # 11 − 3 = 8 L ≥ 5 L de réserve. Pas d'arrêt. Arrivée avec 8,0 L.
        habitude = plan._habitude(self.stations(), SimpleNamespace(total_litres=42.0),
                                  self.VEHICULE, 1.80, 2.0, True)
        self.assertEqual([a.station.infos["id"] for a in habitude.arrets], ["A"])
        self.assertEqual(habitude.arrets[0].litres, 40.2)
        self.assertAlmostEqual(habitude.depense, 76.38, places=2)
        self.assertEqual(habitude.niveau_final, 8.0)

    def test_habitude_plein_quand_il_le_faut(self):
        # Trajet de 47 L : en B, 11 − 8 = 3 L < 5 L. On y fait le plein :
        # 39 L à 1,80 = 70,20 €. Total 76,38 + 70,20 = 146,58 €, arrivée avec
        # 50 − 8 = 42 L.
        habitude = plan._habitude(self.stations(), SimpleNamespace(total_litres=47.0),
                                  self.VEHICULE, 1.80, 2.0, True)
        self.assertEqual([a.station.infos["id"] for a in habitude.arrets], ["A", "B"])
        self.assertAlmostEqual(habitude.depense, 146.58, places=2)
        self.assertEqual(habitude.niveau_final, 42.0)

    def test_chiffrer(self):
        # Le plan du trajet de 42 L : 76,38 € payés, 10 L au départ, 8 L à
        # l'arrivée. Carburant : 76,38 + (10 − 8) × 1,80 = 79,98 €.
        # Avec le temps : 79,98 + 2 € d'arrêt + 6 min × 15 €/h = 83,48 €.
        habitude = plan._habitude(self.stations(), SimpleNamespace(total_litres=42.0),
                                  self.VEHICULE, 1.80, 2.0, True)
        o = plan._chiffrer(habitude, 10.0, 1.80, 2.0, 15.0)
        self.assertEqual((o.nb_arrets, o.detour_km, o.detour_min, o.detour_estime), (1, 4.0, 6.0, False))
        self.assertAlmostEqual(o.cout_carburant, 79.98, places=2)
        self.assertAlmostEqual(o.cout_avec_temps, 83.48, places=2)

    def test_chiffrer_detour_non_mesure(self):
        # 1,2 km non mesuré : estimé à 60 km/h, soit 1,2 min, et signalé.
        s = station_essai("C", 1.0, 1.80, detour_km=1.2, mesure=False)
        p = optimisation.simuler([(s, 20.0)], 5.0, 10.0, 50.0, 1.80)
        o = plan._chiffrer(p, 10.0, 1.80, 2.0, 15.0)
        # La carte affiche 1 min (arrondi par arrêt, comme le tableau) et le
        # temps est compté sur ces minutes affichées : 1 × 15/60 = 0,25 €.
        self.assertEqual((o.detour_min, o.minutes_exactes, o.detour_estime), (1, 1.2, True))
        self.assertAlmostEqual(o.cout_avec_temps - o.cout_carburant, 2.0 + 0.25, places=2)

    def test_choix_des_options(self):
        conseillee = option_essai(1, 2.0, 80.00, "C")
        rapide = option_essai(0, 0.0, 81.00, "R")          # plus rapide, plus chère : gardée
        lente_peu_utile = option_essai(2, 6.0, 79.80, "L")  # 0,20 € de mieux que C : écartée
        econome = option_essai(2, 8.0, 79.40, "E")          # 0,60 € de mieux que C : gardée
        doublon = option_essai(1, 2.0, 80.00, "C")          # mêmes arrêts que C : écarté
        meme_temps = option_essai(1, 2.3, 80.10, "T")       # même temps que C, plus chère : écartée
        gardees = plan._choisir_options(
            [conseillee, rapide, lente_peu_utile, econome, doublon, meme_temps], conseillee)
        self.assertEqual(gardees, [rapide, conseillee, econome])
        self.assertEqual([plan._etiquettes(o, gardees, conseillee, None) for o in gardees],
                         [["rapide"], ["conseillee"], ["economique"]])

    def test_l_habitude_ecarte_les_options_sans_interet(self):
        # X (2 arrêts, 4 min, 78,60 €) rapporte 0,40 € de plus que la
        # conseillée (1 arrêt, 1 min, 79,00 €) : elle seule ne l'écarterait
        # pas. Mais l'habitude (1 arrêt, 3 min, 78,50 €) est plus rapide et
        # moins chère : X n'a aucun intérêt.
        conseillee = option_essai(1, 1.0, 79.00, "C")
        x = option_essai(2, 4.0, 78.60, "X")
        self.assertEqual(plan._choisir_options([conseillee, x], conseillee), [conseillee, x])
        habitude = option_essai(1, 3.0, 78.50, "H")
        self.assertEqual(plan._choisir_options([conseillee, x], conseillee, habitude), [conseillee])
        # À temps égal, une option plus chère que l'habitude est écartée.
        meme_temps = option_essai(1, 3.2, 78.70, "T")
        self.assertEqual(plan._choisir_options([conseillee, meme_temps], conseillee, habitude),
                         [conseillee])

    def test_pas_d_ecart_en_cascade(self):
        # Cas relevé à la relecture : S0 (conseillée, sur la route, 31,96 €),
        # S1 (1 min, 31,78 €), S2 (4 min, 31,56 €). S0 écarte S1 (0,18 € de
        # mieux seulement) ; S2 rapporte 0,40 € de plus que S0 : elle reste,
        # même si S1, écartée, ne la vaut qu'à 0,22 € près.
        s0, s1, s2 = (option_essai(1, 0.0, 31.96, "A"), option_essai(1, 1.0, 31.78, "B"),
                      option_essai(1, 4.0, 31.56, "C"))
        self.assertEqual(plan._choisir_options([s0, s1, s2], s0), [s0, s2])
        # Et pas de cycle : A, B, C à moins d'une demi-minute deux à deux ne
        # peuvent pas s'écarter l'une l'autre jusqu'à disparaître toutes.
        d = option_essai(2, 0.0, 9.00, "D")
        a, b, c = (option_essai(1, 0.0, 10.25, "E"), option_essai(1, 0.4, 10.10, "F"),
                   option_essai(1, 0.8, 10.00, "G"))
        gardees = plan._choisir_options([d, a, b, c], d)
        # B fait perdre le même temps que A (5 min d'arrêt, détour arrondi à
        # 0 min) pour 0,15 € de moins : A est écartée. C (1 min) ne rapporte
        # que 0,10 € de plus que B : écartée aussi.
        self.assertEqual(gardees, [b, d])
        # Une option déjà gardée n'est jamais rendue inutile par une option
        # vue après elle : P (2 arrêts, 3,8 min, 156,08 €) et Q (2 arrêts,
        # 4,0 min, 155,50 €) affichent le même temps ; seule Q, moins chère,
        # est gardée, et c'est elle « la plus rapide ».
        conseillee = option_essai(2, 10.0, 150.00, "D")
        p, q = option_essai(2, 3.8, 156.08, "P"), option_essai(2, 4.0, 155.50, "Q")
        gardees = plan._choisir_options([conseillee, p, q], conseillee)
        self.assertEqual(gardees, [q, conseillee])
        self.assertEqual(plan._etiquettes(q, gardees, conseillee, None), ["rapide"])

    def test_ordre_selon_le_temps_perdu(self):
        # Un arrêt de plus mais deux minutes de détour (2 × 5 + 2 = 12 min)
        # passe avant un seul arrêt à 32 minutes de détour (37 min).
        lente = option_essai(1, 32.0, 80.00, "L")
        deux_arrets = option_essai(2, 1.9, 84.00, "D")
        gardees = plan._choisir_options([deux_arrets, lente], deux_arrets)
        self.assertEqual(gardees, [deux_arrets, lente])
        self.assertEqual([plan._duree(o) for o in gardees], [12, 37])

    def test_etiquette_economique_seulement_sous_l_habitude(self):
        # La moins chère des options coûte plus que l'habitude : elle n'est
        # pas « la plus économique ».
        habitude = option_essai(1, 3.0, 53.85, "H")
        rapide = option_essai(1, 0.0, 54.39, "R")
        conseillee = option_essai(1, 1.2, 53.99, "C")
        gardees = plan._choisir_options([conseillee, rapide], conseillee, habitude)
        self.assertEqual(gardees, [rapide, conseillee])
        self.assertEqual(plan._etiquettes(conseillee, gardees, conseillee, habitude), ["conseillee"])
        self.assertEqual(plan._etiquettes(rapide, gardees, conseillee, habitude), ["rapide"])

    def test_etiquette_economique_a_cinq_centimes_pile(self):
        # 128,26 − 128,21 = 0,05 € : la carte annonce « 0,05 € d'économie »,
        # l'étiquette doit suivre (en virgule flottante, 128,26 − 0,05 vaut
        # 128,2099…, et la comparaison directe échouait).
        habitude = option_essai(1, 3.0, 128.26, "H")
        conseillee = option_essai(1, 0.0, 128.60, "C")
        autre = option_essai(1, 2.0, 128.21, "O")
        gardees = plan._choisir_options([conseillee, autre], conseillee, habitude)
        self.assertEqual(gardees, [conseillee, autre])
        self.assertEqual(plan._etiquettes(autre, gardees, conseillee, habitude), ["economique"])

    def test_habitude_sous_la_reserve_refusee(self):
        # Sans arrêt, 44 L au départ, réserve 5 L : un trajet de 40 L arrive
        # avec 4 L, sous la réserve (refusé) ; un trajet de 30 L avec 14 L (accepté).
        vehicule = dict(reservoir_l=50, reserve_l=5, niveau_depart_l=44.0)
        p = optimisation.simuler([], 40.0, 44.0, 50.0, 1.80)
        self.assertEqual(p.niveau_final, 4.0)
        self.assertFalse(plan._respecte_la_reserve(p, vehicule))
        p = optimisation.simuler([], 30.0, 44.0, 50.0, 1.80)
        self.assertTrue(plan._respecte_la_reserve(p, vehicule))
        # Parti sous la réserve, on peut arriver à la première pompe en dessous.
        a = station_essai("A", 3.0, 1.80)
        vehicule = dict(reservoir_l=50, reserve_l=5, niveau_depart_l=4.0)
        p = optimisation.simuler([(a, 50.0)], 20.0, 4.0, 50.0, 1.80)
        self.assertEqual(p.arrets[0].niveau_arrivee, 1.0)
        self.assertTrue(plan._respecte_la_reserve(p, vehicule))

    def test_rejouer_compte_comme_les_habitudes(self):
        # Cas relevé à la relecture. Station A après 0,156 L (km 2,6 à
        # 6 L/100), 1,719 €, 0,18 L de détour ; 15,5 L au départ ; trajet de
        # 21,762 L ; réservoir de 50 L. Les deux façons de faire le plein chez A.
        #
        # Au litre près (habitude) : on arrive à la pompe avec 15,5 − 0,156 −
        # 0,09 = 15,254 L et l'on met 34,746 L, affichés 34,7 L, payés au
        # centilitre près : 34,746 × 1,719 = 59,73 €. On repart avec 50 − 0,09
        # = 49,91 L et l'on arrive avec 49,91 − 21,606 = 28,304 L, soit 28,3 L.
        # Au dixième de litre (calcul optimal) : A est au pas 2 (0,156 arrondi
        # à 0,2 L), le détour fait 2 pas, 1 à l'aller : on arrive à la pompe au
        # pas 155 − 2 − 1 = 152 et l'on met 500 − 152 = 348 pas, 34,8 L
        # (59,82 €). Sans recomptage, la page annonçait 0,17 € de plus que
        # l'habitude pour exactement le même plein.
        s = optimisation.Station(0.156, 1.719, 0.18, {"id": "A", "sens": 0, "km": 2.6,
                                                     "detour_km": 3.0, "detour_exact": True}, cout_fixe=1.0)
        vehicule = dict(reservoir_l=50.0, reserve_l=5.0, niveau_depart_l=15.5)
        optimal = optimisation.optimiser([s], 21.762, 15.5, 50.0, 5.0, 1.781, 2.0)
        self.assertEqual((optimal.arrets[0].litres, optimal.depense), (34.8, 59.82))
        habitude = optimisation.simuler([(s, 50.0)], 21.762, 15.5, 50.0, 1.781, 2.0)
        self.assertEqual((habitude.arrets[0].litres, habitude.depense, habitude.niveau_final),
                         (34.7, 59.73, 28.3))
        rejoue = plan._rejouer(optimal, SimpleNamespace(total_litres=21.762), vehicule, 1.781, 2.0)
        self.assertEqual((rejoue.arrets[0].litres, rejoue.depense, rejoue.niveau_final),
                         (34.7, 59.73, 28.3))
        # Le restant est valorisé au litre près : 28,304 × 1,781 = 50,41 €.
        self.assertEqual(rejoue.valeur_restant, 50.41)

    def test_compte_au_litre_exact(self):
        # Cas relevé à la relecture : deux plans qui ne diffèrent que par la
        # quantité mise à la même station S (km 0 du calcul : après 10 L, sur
        # la route, 1,889 €). 20,04 L au départ, trajet de 30 L, restant
        # compté 1,876 €.
        #
        # Plein : on arrive avec 10,04 L, on met 39,96 L (affichés 40,0 L),
        # payés 39,96 × 1,889 = 75,48 € ; arrivée avec 50 − 20 = 30 L.
        # Carburant : 75,48444 − 30 × 1,876 + 20,04 × 1,876 = 56,80 €.
        # 37,9 L : payés 71,5931 € ; arrivée avec 10,04 + 37,9 − 20 = 27,94 L.
        # Carburant : 71,5931 − 27,94 × 1,876 + 37,59504 = 56,77 €.
        # L'écart, 2,06 L × (1,889 − 1,876) = 0,03 €, est le même prix. Compté
        # sur les litres et le niveau affichés (40,0 L ; 27,9 L), il aurait
        # été de 56,88 − 56,84 = 0,04 €, et l'erreur va jusqu'à 0,40 € sur un
        # plan de plusieurs arrêts.
        s = optimisation.Station(10.0, 1.889, 0.0, {"id": "S", "sens": 0, "km": 166.7,
                                                   "detour_km": 0.0, "detour_exact": True})
        plein = optimisation.simuler([(s, 50.0)], 30.0, 20.04, 50.0, 1.876)
        partiel = optimisation.simuler([(s, 37.9)], 30.0, 20.04, 50.0, 1.876)
        self.assertEqual((plein.arrets[0].litres, plein.depense, plein.niveau_final),
                         (40.0, 75.48, 30.0))
        self.assertEqual((partiel.depense, partiel.niveau_final), (71.59, 27.9))
        a = plan._chiffrer(plein, 20.04, 1.876, 2.0, 15.0)
        b = plan._chiffrer(partiel, 20.04, 1.876, 2.0, 15.0)
        self.assertEqual((a.cout_carburant, b.cout_carburant), (56.80, 56.77))
        self.assertEqual(plan._economie(b, a), 0.03)

    def test_rejouer_complete_pour_garder_la_reserve(self):
        # Le calcul au dixième de litre conseille 25,0 L chez S, au départ.
        # Au litre exact, le trajet fait 30,06 L : on arriverait avec 10 + 25
        # − 30,06 = 4,94 L, affichés 4,9 L, sous la réserve de 5 L. Le
        # recomptage met 0,1 L de plus : 25,1 L, arrivée avec 5,04 L (5,0 L).
        s = optimisation.Station(0.0, 1.80, 0.0, {"id": "S", "sens": 0, "km": 0.0,
                                                 "detour_km": 0.0, "detour_exact": True})
        vehicule = dict(reservoir_l=50.0, reserve_l=5.0, niveau_depart_l=10.0)
        optimal = optimisation.Plan([optimisation.Arret(s, 25.0, 10.0, 35.0, False)],
                                    5.0, 45.0, 2.0, 9.0, 38.0)
        rejoue = plan._rejouer(optimal, SimpleNamespace(total_litres=30.06), vehicule, 1.80, 2.0)
        self.assertEqual((rejoue.arrets[0].litres, rejoue.niveau_final), (25.1, 5.0))
        self.assertTrue(plan._respecte_la_reserve(rejoue, vehicule))
        # Un plein ne se complète pas : le plan reste tel quel.
        plein = optimisation.Plan([optimisation.Arret(s, 40.0, 10.0, 50.0, True)],
                                  4.9, 72.0, 2.0, 8.82, 65.18)
        rejoue = plan._rejouer(plein, SimpleNamespace(total_litres=45.06), vehicule, 1.80, 2.0)
        self.assertEqual((rejoue.arrets[0].litres, rejoue.niveau_final), (40.0, 4.9))

    def test_rejouer_ne_complete_pas_avant_un_plein(self):
        # A (au départ, 10 L, pas un plein), puis B après 14 L, où l'on fait
        # le plein. Trajet de 60,06 L : en B on arrive avec 10 + 10 − 14 = 6 L,
        # on remplit à 50 L, et l'on arrive avec 50 − 46,06 = 3,94 L, sous la
        # réserve. Mettre plus chez A ne changerait rien (le plein de B remet
        # le réservoir à ras) : A garde ses 10 L.
        def station(nom, avant):
            return optimisation.Station(avant, 1.80, 0.0, {"id": nom, "sens": 0, "km": avant * 20,
                                                          "detour_km": 0.0, "detour_exact": True})
        a, b = station("A", 0.0), station("B", 14.0)
        vehicule = dict(reservoir_l=50.0, reserve_l=5.0, niveau_depart_l=10.0)
        optimal = optimisation.Plan([optimisation.Arret(a, 10.0, 10.0, 20.0, False),
                                     optimisation.Arret(b, 44.0, 6.0, 50.0, True)],
                                    3.9, 97.2, 4.0, 7.02, 94.18)
        rejoue = plan._rejouer(optimal, SimpleNamespace(total_litres=60.06), vehicule, 1.80, 2.0)
        self.assertEqual([x.litres for x in rejoue.arrets], [10.0, 44.0])
        self.assertEqual(rejoue.niveau_final, 3.9)

    def test_la_plus_rapide_departagee_par_les_minutes_exactes(self):
        # L'habitude et l'option X affichent toutes deux 1 arrêt et 2 min de
        # détour. Les minutes exactes départagent : 1,6 min pour X contre
        # 2,4 pour l'habitude. X est donc au moins aussi rapide que
        # l'habitude, et c'est la plus rapide des options gardées.
        habitude = option_essai(1, 2, 80.00, "H")
        habitude.minutes_exactes = 2.4
        x = option_essai(1, 2, 79.00, "X")
        x.minutes_exactes = 1.6
        econome = option_essai(2, 8, 78.00, "E")
        gardees = [x, econome]
        self.assertEqual(plan._etiquettes(x, gardees, x, habitude), ["conseillee", "rapide"])
        # Le contraire : 2,4 min pour X contre 1,6 pour l'habitude. X n'est
        # plus rapide que l'habitude qu'en apparence : pas d'étiquette.
        habitude.minutes_exactes, x.minutes_exactes = 1.6, 2.4
        self.assertEqual(plan._etiquettes(x, gardees, x, habitude), ["conseillee"])

    def test_station_au_km_cinq_virgule_zero_trois(self):
        # 5,03 km s'affiche « km 5,0 » : la station est au départ, et la
        # phrase le dit, comme l'habitude qui la choisit.
        s = station_essai("D", 0.2, 1.80)
        s.infos.update(ville="Départville", enseigne="Delta", km_sens=5.03, km=5.03, prix=1.80)
        p = optimisation.simuler([(s, 20.0)], 30.0, 20.0, 50.0, 1.85)
        self.assertTrue(plan._conseil(p, 1.85).startswith(
            "Mettez 20 L avant de partir, chez Delta de Départville"))
        # 5,06 km s'affiche « km 5,1 » : plus au départ. La page et la phrase
        # le donnent alors à l'unité, « km 5 ».
        s.infos.update(km_sens=5.06, km=5.06)
        self.assertTrue(plan._conseil(p, 1.85).startswith(
            "Inutile de passer à la pompe avant de partir ; au km 5, mettez 20 L"))

    def test_plein_de_depart_pas_pour_quelques_decilitres(self):
        # 49,9 L dans un réservoir de 50 L : l'habitude ne fait pas le détour
        # jusqu'à A pour 0,3 L (moins de deux litres).
        vehicule = dict(reservoir_l=50, reserve_l=5, niveau_depart_l=49.9)
        habitude = plan._habitude(self.stations()[:1], SimpleNamespace(total_litres=20.0),
                                  vehicule, 1.80, 2.0, True)
        self.assertEqual(habitude.arrets, [])

    def test_la_conseillee_est_toujours_gardee(self):
        habitude = option_essai(0, 0.0, 50.00, "H")
        conseillee = option_essai(1, 5.0, 50.10, "C")
        self.assertEqual(plan._choisir_options([conseillee], conseillee, habitude), [conseillee])

    def test_au_plus_quatre_options(self):
        # Six options qui valent toutes la peine. On garde la conseillée (2
        # arrêts, 10 min, 82 €), la plus rapide (90 €), la plus économique
        # (81 €), puis la plus proche de la conseillée selon les réglages :
        # coût avec le temps 85 + 2 = 87,00 pour (1 arrêt, 0 min), contre
        # 84 + 2 + 1,25 = 87,25 et 83 + 4 + 1,25 = 88,25 pour les autres.
        options = [option_essai(n, m, c, f"O{i}") for i, (n, m, c) in enumerate(
            [(0, 0.0, 90.0), (1, 0.0, 85.0), (1, 5.0, 84.0), (2, 5.0, 83.0),
             (2, 10.0, 82.0), (3, 10.0, 81.0)])]
        gardees = plan._choisir_options(options, options[4])
        self.assertEqual(gardees, [options[0], options[1], options[4], options[5]])
        self.assertEqual(plan._etiquettes(options[5], gardees, options[4], None), ["economique"])

    def test_phrases(self):
        s = station_essai("B", 10.0, 1.80)
        s.infos.update(ville="Milieuville", enseigne="Bêta", km_sens=200.0, km=200.0, prix=1.80)
        p = optimisation.simuler([(s, 50.0)], 30.0, 20.0, 50.0, 1.85)
        self.assertEqual(
            plan._conseil(p, 1.85, economie=4.2, nom_reference="Plein avant de partir"),
            "Inutile de passer à la pompe avant de partir ; au km 200, faites le plein chez "
            "Bêta de Milieuville (1,800 €). Vous économisez 4,20 € par rapport à votre "
            "habitude (plein avant de partir).")
        self.assertTrue(plan._conseil(p, 1.85, economie=-1.5, nom_reference="Plein avant de partir",
                                      plus_rapide=True)
                        .endswith("C'est 1,50 € de plus que votre habitude (plein avant de "
                                  "partir), pour gagner du temps."))
        # Plus cher sans être plus rapide : on ne prétend pas gagner du temps.
        self.assertTrue(plan._conseil(p, 1.85, economie=-1.5, nom_reference="Plein avant de partir")
                        .endswith("C'est 1,50 € de plus que votre habitude (plein avant de partir)."))
        # Moins de cinq centimes d'écart : même prix, comme sur la carte.
        self.assertTrue(plan._conseil(p, 1.85, economie=0.04, nom_reference="Plein avant de partir")
                        .endswith("Cela revient au même prix que votre habitude (plein avant de partir)."))
        self.assertTrue(plan._conseil(p, 1.85, economie=0.0, nom_reference="Plein avant de partir")
                        .endswith("Cela revient au même prix que votre habitude (plein avant de partir)."))
        # Moins de dix litres : au dixième, comme le tableau des arrêts.
        p = optimisation.simuler([(s, 4.8)], 30.0, 30.0, 50.0, 1.85)
        self.assertIn("au km 200, mettez 4,8 L chez Bêta", plan._conseil(p, 1.85))
        p = optimisation.simuler([(s, 36.5)], 30.0, 10.0, 50.0, 1.85)
        self.assertIn("au km 200, mettez 37 L chez Bêta", plan._conseil(p, 1.85))
        # Sans habitude, la comparaison se fait avec le plan conseillé.
        self.assertTrue(plan._conseil(p, 1.85, economie=0.8).endswith(
            "Vous économisez 0,80 € par rapport au plan conseillé."))
        vide = optimisation.simuler([], 10.0, 20.0, 50.0, 1.85)
        self.assertEqual(plan._conseil(vide, 1.85, conseille=False),
                         "Aucun arrêt : vous avez de quoi faire le trajet.")


if __name__ == "__main__":
    unittest.main()


class CheminDeLaStation(unittest.TestCase):
    """Où quitter sa route, comment aller à la station, où reprendre la route."""

    # Route droite vers le nord, de 44,00 à 44,10 (11 points), annoncée à
    # 10 km par l'IGN : chaque centième de degré compte pour 1 km. Le trajet
    # par la station quitte la route à 44,04 (km 4), part vers l'est jusqu'à
    # -0,99, monte jusqu'à la station (44,05), puis à 44,06, et revient sur la
    # route à 44,06 (km 6).
    ROUTE = [(44.0 + i / 100, -1.0) for i in range(11)]
    VIA = ROUTE[:5] + [(44.04, -0.99), (44.05, -0.99), (44.06, -0.99)] + ROUTE[6:]

    def reponses(self, via_km=12.0, via_min=14.5):
        # La station est au 7e point : 4 × 1,112 km sur la route, 0,800 km
        # vers l'est (un centième de degré de longitude à 44° de latitude),
        # 1,112 km vers le nord, soit 6,360 km sur 12,720 au total : la
        # moitié du trajet, 6,0 des 12,0 km annoncés.
        via = {"distance": via_km, "duration": via_min, "geometry": geometrie(self.VIA),
               "portions": [{"distance": 6.0}, {"distance": 6.0}]}
        direct = {"distance": 10.0, "duration": 10.0, "geometry": geometrie(self.ROUTE),
                  "portions": [{"distance": 10.0}]}
        return via, direct

    def test_sortie_retour_et_detour(self):
        d = acces.analyser(*self.reponses())
        # Détour : 12,0 − 10,0 = 2,0 km ; 14,5 − 10 = 4,5 min.
        self.assertAlmostEqual(d.km, 2.0)
        self.assertAlmostEqual(d.minutes, 4.5)
        # On quitte la route au km 4 et on la retrouve au km 6 : 4 km de route
        # commune avant, 10 − 6 = 4 km après.
        self.assertAlmostEqual(d.sortie_km, 4.0, places=6)
        self.assertAlmostEqual(d.retour_km, 6.0, places=6)
        self.assertAlmostEqual(d.commun_avant_km, 4.0, places=6)
        self.assertAlmostEqual(d.commun_apres_km, 4.0, places=6)
        # Le tracé du détour va de la sortie au retour, station comprise.
        self.assertEqual(d.trace, [(44.04, -1.0), (44.04, -0.99), (44.05, -0.99),
                                   (44.06, -0.99), (44.06, -1.0)])
        self.assertEqual(d.station, (44.05, -0.99))

    def test_station_sur_la_route(self):
        # Le trajet par la station suit la route d'un bout à l'autre (une
        # station au bord de la chaussée) : on ne la quitte pas.
        via = {"distance": 10.05, "duration": 10.5, "geometry": geometrie(self.ROUTE),
               "portions": [{"distance": 5.0}, {"distance": 5.05}]}
        direct = {"distance": 10.0, "duration": 10.0, "geometry": geometrie(self.ROUTE),
                  "portions": [{"distance": 10.0}]}
        d = acces.analyser(via, direct)
        self.assertAlmostEqual(d.sortie_km, d.retour_km, places=6)
        self.assertAlmostEqual(d.km, 0.05)
        self.assertEqual(len(d.trace), 1)

    def test_demi_tour_sur_la_route(self):
        # On dépasse la station par la route, on fait demi-tour au km 7 et
        # l'on revient sur la même chaussée jusqu'à elle (44,05 ; -0,9995),
        # puis l'on repart vers le nord. Le demi-tour fait quitter sa route :
        # la sortie est au km 7, là où l'on recule.
        station = (44.05, -0.9995)
        via_points = self.ROUTE[:8] + [(44.06, -1.0), station, (44.06, -1.0)] + self.ROUTE[7:]
        via = {"distance": 14.0, "duration": 16.0, "geometry": geometrie(via_points),
               "portions": [{"distance": 9.0}, {"distance": 5.0}]}
        direct = {"distance": 10.0, "duration": 10.0, "geometry": geometrie(self.ROUTE),
                  "portions": [{"distance": 10.0}]}
        d = acces.analyser(via, direct)
        self.assertAlmostEqual(d.sortie_km, 7.0, places=6)
        self.assertAlmostEqual(d.km, 4.0)

    def test_reponse_inattendue(self):
        with self.assertRaises(itineraire.ServiceIndisponible):
            acces.analyser({"distance": 1.0}, {"distance": 1.0})

    def test_consignes(self):
        # Étapes de 12 km en tout (autant que le trajet) : la sortie est au
        # km 4, le retour au km 8.
        def etape(genre, km, nom="", sens=None, **autres):
            instruction = {"type": genre, **({"modifier": sens} if sens else {}), **autres}
            return {"instruction": instruction, "distance": km, "attributes": {"name": nom}}
        via = {"portions": [
            {"steps": [etape("depart", 4.0, "RTE DE TEST"),
                       etape("turn", 1.0, "CHE DES PINS", "right"),
                       etape("turn", 1.0, "R DE LA GARE", "left"),
                       etape("arrive", 0.0, "R DE LA GARE", "right")]},
            {"steps": [etape("depart", 1.0, "R DE LA GARE"),
                       etape("turn", 0.5, "CHE DU LAC", "left"),
                       etape("new name", 0.5, "CHE DU MOULIN", "straight"),
                       etape("turn", 4.0, "RTE DE TEST", "right"),
                       etape("arrive", 0.0, "RTE DE TEST")]},
        ]}
        self.assertEqual(acces.consignes(via, 12.0, 4.0, 8.0), [
            {"texte": "Tournez à droite sur Chemin des Pins", "km": 1.0, "role": "sortie"},
            {"texte": "Tournez à gauche sur Rue de la Gare", "km": 1.0, "role": None},
            {"texte": "La station est sur votre droite", "km": None, "role": "station"},
            {"texte": "Repartez de la station par Rue de la Gare", "km": 1.0, "role": "station"},
            # Le changement de nom de la voie ne fait pas une consigne de plus.
            {"texte": "Tournez à gauche sur Chemin du Lac", "km": 1.0, "role": None},
            {"texte": "Tournez à droite sur Route de Test", "km": None, "role": "retour"},
        ])
        # Sans consignes de l'IGN (mesure seule), aucune consigne.
        self.assertEqual(acces.consignes({"portions": [{}]}, 12.0, 4.0, 8.0), [])

    def test_textes(self):
        def texte(genre, nom="", sens=None, **autres):
            instruction = {"type": genre, **({"modifier": sens} if sens else {}), **autres}
            return acces.texte({"instruction": instruction, "attributes": {"name": nom}})
        self.assertEqual(texte("roundabout", "RTE DE TEST", exit=2),
                         "Au rond-point, prenez la 2e sortie sur Route de Test")
        self.assertEqual(texte("roundabout", exit=1), "Au rond-point, prenez la 1re sortie")
        self.assertEqual(texte("fork", "A63", "slight right"),
                         "À l'embranchement, gardez la droite vers A63")
        self.assertEqual(texte("off ramp", "D834", "slight right"),
                         "Prenez la sortie légèrement à droite vers D834")
        self.assertEqual(texte("turn", sens="uturn"), "Faites demi-tour")
        self.assertEqual(texte("end of road", "RTE DE TEST", "left"),
                         "Au bout de la route, tournez à gauche sur Route de Test")
        self.assertEqual(texte("merge", "Autoroute des Estuaires/Autoroute des Landes"),
                         "Insérez-vous sur Autoroute des Estuaires")
        self.assertEqual(texte("arrive"), "Vous êtes à la station")
        self.assertEqual(texte("inconnu", "RTE DE TEST"), "Continuez sur Route de Test")

    def test_noms_de_voie(self):
        for brut, lisible in [("RTE D'ESCOURCE", "Route d'Escource"),
                              ("AV DE LA GARE", "Avenue de la Gare"),
                              ("ZA MOULIN DE HAUT", "ZA Moulin de Haut"),
                              ("ST PAUL LES DAX", "Saint Paul les Dax"),
                              ("ALL DES CHENES-LIEGES", "Allée des Chenes-Lieges"),
                              ("D834", "D834"), ("A 63", "A 63"),
                              ("Route de Bordeaux", "Route de Bordeaux"),
                              ("", ""), (None, "")]:
            self.assertEqual(acces.nom_de_voie(brut), lisible)


class MesureDuDetour(unittest.TestCase):
    """La portion de route mesurée s'allonge quand le chemin de la station en
    sort dès son début (ou n'y revient qu'à sa fin)."""

    def setUp(self):
        self.it = itineraire.lire_reponse(reponse_ign())
        # Une station ordinaire au km 20, à 0,5 km de la route : portion de
        # 3 + 2 × 0,5 = 4 km de part et d'autre, du km 16 au km 24.
        self.candidat = {"sens": 0, "km_sens": 20.0, "ecart_km": 0.5, "voie_rapide": False,
                         "latitude": 44.18, "longitude": -0.99}
        self.demandes = []

    def mesurer(self, sort_tout_de_suite):
        """sort_tout_de_suite(longueur_km) : le chemin quitte-t-il la route dès
        le premier point, pour une portion de cette longueur ?"""
        def reponse(avant, apres, etapes=(), eviter_autoroutes=False, details=False):
            longueur = (apres[0] - avant[0]) * 111.2
            if etapes:
                self.demandes.append(round(longueur))
            self.etapes = etapes
            r = reponse_detour(avant, apres, etapes)
            if etapes and sort_tout_de_suite(longueur):
                # Le chemin part vers l'est dès le premier point, et ne
                # retrouve la route qu'au milieu de la portion.
                crochet = (avant[0], avant[1] + 0.004)
                milieu = ((avant[0] + apres[0]) / 2, (avant[1] + apres[1]) / 2)
                r["geometry"] = geometrie([avant, crochet, tuple(etapes[0]), milieu, apres])
            return r
        with mock.patch.object(itineraire, "reponse", side_effect=reponse):
            return plan._mesurer_detour([self.it], self.candidat)

    def test_pas_d_elargissement_quand_le_chemin_suit_la_route(self):
        km, minutes, bornes = self.mesurer(lambda longueur: False)
        self.assertAlmostEqual(km, 0.6)
        self.assertAlmostEqual(minutes, 2.0)
        self.assertEqual(self.demandes, [8])
        self.assertAlmostEqual(bornes["avant_km"], 16.0, places=3)

    def test_portion_doublee(self):
        # Sur 8 km, le chemin sort dès le km 16 : on mesure sur 16 km (km 12
        # à 28), où il suit d'abord la route.
        km, minutes, bornes = self.mesurer(lambda longueur: longueur < 10)
        self.assertEqual(self.demandes, [8, 16])
        self.assertAlmostEqual(bornes["avant_km"], 12.0, places=3)
        self.assertAlmostEqual(bornes["apres_km"], 28.0, places=3)

    def test_deux_elargissements_au_plus(self):
        km, minutes, bornes = self.mesurer(lambda longueur: True)
        self.assertEqual(self.demandes, [8, 16, 32])
        self.assertAlmostEqual(bornes["avant_km"], 4.0, places=3)

    def test_mesure_depuis_le_point_de_la_station(self):
        self.candidat.update(adresse="1 rue de la Gare", code_postal="40000", ville="Essai")
        with mock.patch.object(acces, "point_de_la_station", return_value=(44.1805, -0.9895)) as point:
            self.mesurer(lambda longueur: False)
        point.assert_called_once_with((44.18, -0.99), "1 rue de la Gare 40000 Essai", False)

    def test_pas_d_elargissement_au_depart(self):
        # Station au km 2 : la portion commence au départ du trajet, on ne
        # peut pas la prendre plus tôt. Le chemin en sort tout de suite, mais
        # de chez soi : c'est normal.
        self.candidat.update(km_sens=2.0, latitude=44.018)
        self.mesurer(lambda longueur: True)
        self.assertEqual(len(self.demandes), 1)


class StationAuBordDeLAutoroute(unittest.TestCase):
    """Une station qui borde l'autoroute sans être sur une aire se rejoint par
    la route ordinaire : on l'y rattache avant de mesurer son détour."""

    def test_accroche_sur_la_route_ordinaire(self):
        station = (44.2020, -0.9290)
        # L'IGN rattache la station à 44,2008 ; -0,9293 : 0,0012° de latitude
        # (133 m) et 0,0003° de longitude (24 m), soit 135 m.
        reponse = {"geometry": {"coordinates": [[-0.9293, 44.2008], [-0.9290, 44.2010]]}}
        with mock.patch.object(itineraire, "_demander", return_value=reponse) as demander:
            self.assertEqual(itineraire.accrocher_hors_autoroute(station), (44.2008, -0.9293))
        parametres = demander.call_args[0][0]
        self.assertEqual(parametres["resource"], "bdtopo-pgr")
        self.assertIn('"value": "type_autoroutier"', parametres["constraints"])
        self.assertIn('"value": "bretelle"', parametres["constraints"])
        # Rien de proche (plus de 500 m), ou réponse inattendue : la station
        # reste où elle est.
        loin = {"geometry": {"coordinates": [[-0.9290, 44.2100]]}}
        for reponse in (loin, {"erreur": "?"}):
            with mock.patch.object(itineraire, "_demander", return_value=reponse):
                self.assertEqual(itineraire.accrocher_hors_autoroute(station), station)

    def test_point_de_la_station(self):
        adresse = "67 allée des Genêts 40210 Labouheyre"
        with mock.patch.object(itineraire, "localiser_adresse",
                               return_value=(44.2029, -0.9270)) as localiser, \
             mock.patch.object(itineraire, "accrocher_hors_autoroute",
                               side_effect=lambda p: (round(p[0] - 0.0001, 4), p[1])):
            # Coordonnées au millième de degré : on prend celles de l'adresse.
            self.assertEqual(acces.point_de_la_station((44.202, -0.929), adresse),
                             (44.2029, -0.9270))
            # Coordonnées précises, ou pas d'adresse : rien à chercher.
            self.assertEqual(acces.point_de_la_station((44.20237, -0.93022), adresse),
                             (44.20237, -0.93022))
            self.assertEqual(acces.point_de_la_station((44.202, -0.929), ""), (44.202, -0.929))
            self.assertEqual(localiser.call_count, 1)
            # Au bord d'une voie rapide, retrouvée à son adresse : elle est
            # déjà dans sa rue, inutile de la rattacher.
            self.assertEqual(acces.point_de_la_station((44.202, -0.929), adresse, accrocher=True),
                             (44.2029, -0.9270))
            # Coordonnées précises au bord d'une voie rapide : rattachée à la
            # route ordinaire la plus proche (ici, 0,0001° plus au sud).
            self.assertEqual(acces.point_de_la_station((44.20237, -0.93022), adresse,
                                                       accrocher=True), (44.2023, -0.93022))
        # Adresse introuvable : les coordonnées du fichier, rattachées s'il le faut.
        with mock.patch.object(itineraire, "localiser_adresse", return_value=None), \
             mock.patch.object(itineraire, "accrocher_hors_autoroute",
                               return_value=(44.2015, -0.9285)) as accrocher:
            self.assertEqual(acces.point_de_la_station((44.202, -0.929), adresse), (44.202, -0.929))
            self.assertEqual(acces.point_de_la_station((44.202, -0.929), adresse, accrocher=True),
                             (44.2015, -0.9285))
            accrocher.assert_called_once_with((44.202, -0.929))

    def test_localiser_les_stations_d_un_coup(self):
        # Seules les stations aux coordonnées approximatives et dotées d'une
        # adresse sont cherchées.
        with mock.patch.object(itineraire, "localiser_adresses") as localiser:
            acces.localiser_stations([((44.202, -0.929), "1 rue A 40210 X"),
                                      ((44.20237, -0.93022), "2 rue B 40210 X"),
                                      ((44.3, -1.0), "")])
        localiser.assert_called_once_with([("1 rue A 40210 X", (44.202, -0.929))])

    def test_localiser_des_adresses_en_un_appel(self):
        pres_de = (44.202, -0.929)
        itineraire._adresses.clear()
        itineraire._adresses[("déjà vue", 44.202, -0.929)] = None
        r = mock.Mock()
        # Réponse du service : les colonnes envoyées, puis les résultats. La
        # ligne 0 est trouvée au numéro près à 187 m ; la ligne 1 n'est que la
        # rue ; la ligne 2 est à 0,006° de latitude (667 m).
        r.text = ("n,adresse,lat,lon,result_type,result_score,latitude,longitude\n"
                  "0,67 allée,44.202000,-0.929000,housenumber,0.88,44.202868,-0.926986\n"
                  "1,rue sans numéro,44.202000,-0.929000,street,0.9,44.2025,-0.9280\n"
                  "2,\"1, place loin\",44.202000,-0.929000,housenumber,0.95,44.208,-0.929\n")
        with mock.patch.object(itineraire.httpx, "post", return_value=r) as post:
            itineraire.localiser_adresses([("67 allée", pres_de), ("rue sans numéro", pres_de),
                                           ("1, place loin", pres_de), ("déjà vue", pres_de),
                                           ("67 allée", pres_de)])
        self.assertEqual(post.call_count, 1)
        envoye = post.call_args.kwargs["files"]["data"][1].decode("utf-8")
        self.assertEqual(envoye.splitlines(), [
            "n,adresse,lat,lon", "0,67 allée,44.202000,-0.929000",
            "1,rue sans numéro,44.202000,-0.929000", '2,"1, place loin",44.202000,-0.929000'])
        # Les réponses sont en mémoire : localiser_adresse ne redemande rien.
        with mock.patch.object(itineraire.httpx, "get") as get:
            self.assertEqual(itineraire.localiser_adresse("67 allée", pres_de), (44.202868, -0.926986))
            self.assertIsNone(itineraire.localiser_adresse("rue sans numéro", pres_de))
            self.assertIsNone(itineraire.localiser_adresse("1, place loin", pres_de))
            get.assert_not_called()
        # Tout est déjà connu : aucun appel. Service en panne : rien retenu.
        with mock.patch.object(itineraire.httpx, "post") as post:
            itineraire.localiser_adresses([("67 allée", pres_de)])
            post.assert_not_called()
        with mock.patch.object(itineraire.httpx, "post", side_effect=httpx.ConnectError("hors ligne")):
            itineraire.localiser_adresses([("autre", pres_de)])
        self.assertNotIn(("autre", 44.202, -0.929), itineraire._adresses)

    def test_localiser_une_adresse(self):
        def reponse(genre="housenumber", score=0.8, lat=44.202868, lon=-0.926986):
            r = mock.Mock()
            r.json.return_value = {"features": [{"properties": {"type": genre, "score": score},
                                                 "geometry": {"coordinates": [lon, lat]}}]}
            return r
        pres_de = (44.202, -0.929)
        itineraire._adresses.clear()
        # Au numéro près, à 187 m : retenue (et gardée en mémoire).
        with mock.patch.object(itineraire.httpx, "get", return_value=reponse()) as get:
            self.assertEqual(itineraire.localiser_adresse("67 allée", pres_de), (44.202868, -0.926986))
            self.assertEqual(itineraire.localiser_adresse("67 allée", pres_de), (44.202868, -0.926986))
            self.assertEqual(get.call_count, 1)
        # Seulement la rue, score trop faible, ou à 0,006° de latitude (667 m) : écartée.
        for mauvaise in (reponse(genre="street"), reponse(score=0.4), reponse(lat=44.208)):
            itineraire._adresses.clear()
            with mock.patch.object(itineraire.httpx, "get", return_value=mauvaise):
                self.assertIsNone(itineraire.localiser_adresse("67 allée", pres_de))
        itineraire._adresses.clear()
        with mock.patch.object(itineraire.httpx, "get", side_effect=httpx.ConnectError("hors ligne")):
            self.assertIsNone(itineraire.localiser_adresse("67 allée", pres_de))

    def test_qui_accrocher(self):
        it = itineraire.lire_reponse(reponse_ign())
        base_candidat = {"km_sens": 40.0, "ecart_km": 0.2}
        # Sur voie rapide, station ordinaire : rattachée. Sur une aire, ou au
        # bord d'une route ordinaire : telle quelle.
        for voie_rapide, sur_autoroute, attendu in ((True, 0, True), (True, 1, False),
                                                    (False, 0, False)):
            candidat = {**base_candidat, "voie_rapide": voie_rapide, "sur_autoroute": sur_autoroute}
            self.assertEqual(plan._bornes(it, candidat, 5.0)["accrocher"], attendu)


class MemoireDesItineraires(unittest.TestCase):
    """Deux mesures menées en parallèle peuvent demander le même trajet : il
    n'est demandé qu'une fois à l'IGN."""

    def setUp(self):
        itineraire._cache.clear()
        self.addCleanup(itineraire._cache.clear)

    def _deux_demandes(self, reponses):
        entree, liberer = threading.Event(), threading.Event()
        suite = iter(reponses)

        def get(*args, **kwargs):
            entree.set()
            liberer.wait(5)
            reponse = next(suite)
            if isinstance(reponse, Exception):
                raise reponse
            return reponse

        resultats = []

        def demander():
            try:
                resultats.append(itineraire._demander({"start": "1,2"}))
            except itineraire.ServiceIndisponible as erreur:
                resultats.append(erreur)

        with mock.patch.object(itineraire.httpx, "get", side_effect=get) as appel:
            premier = threading.Thread(target=demander)
            premier.start()
            entree.wait(5)
            second = threading.Thread(target=demander)
            second.start()
            time.sleep(0.05)     # le second attend la réponse du premier
            liberer.set()
            premier.join(5)
            second.join(5)
        return appel.call_count, resultats

    def test_une_seule_demande(self):
        reponse = mock.Mock(status_code=200)
        reponse.json.return_value = {"distance": 1}
        appels, resultats = self._deux_demandes([reponse])
        self.assertEqual(appels, 1)
        self.assertEqual(resultats, [{"distance": 1}, {"distance": 1}])

    def test_le_second_reessaie_si_le_premier_echoue(self):
        reponse = mock.Mock(status_code=200)
        reponse.json.return_value = {"distance": 1}
        appels, resultats = self._deux_demandes([httpx.ConnectError("coupure"), reponse])
        self.assertEqual(appels, 2)
        self.assertIsInstance(resultats[0], itineraire.ServiceIndisponible)
        self.assertEqual(resultats[1], {"distance": 1})
