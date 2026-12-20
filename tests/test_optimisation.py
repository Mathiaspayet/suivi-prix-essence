"""Le calcul du plan de ravitaillement : cas faits à la main et essai exhaustif."""
from tests import verifier_isolement

import itertools
import math
import random
import unittest

from carburants.trajet.optimisation import (
    PAS_LITRES, Station, TrajetImpossible, optimiser, simuler,
)


def setUpModule():
    verifier_isolement()


class CasCalculesALaMain(unittest.TestCase):
    """Chaque résultat attendu est recalculé en commentaire, à la main."""

    def test_deux_stations_dont_une_bon_marche(self):
        # Trajet de 30 L, départ avec 10 L, réservoir de 40 L, réserve de 5 L.
        # A à 2,00 €/L après 4 L consommés, B à 1,50 €/L après 20 L.
        # Le restant vaut 1,80 €/L à l'arrivée ; un arrêt coûte 1 €.
        #
        # Sans arrêt : 10 − 30 < 5, impossible.
        # En A on arrive avec 10 − 4 = 6 L. Pour arriver en B (16 L plus loin)
        # avec la réserve, il faut repartir avec 21 L : acheter 15 L, 30,00 €.
        # En B on arrive avec 5 L. B (1,50) est moins cher que la valeur à
        # l'arrivée (1,80) : on remplit, 35 L, 52,50 €. Il reste à l'arrivée
        # 40 − 10 = 30 L, valant 54,00 €.
        # Coût net : 30,00 + 52,50 + 2 × 1 − 54,00 = 30,50 €.
        #
        # L'autre façon d'arriver, tout acheter en A : il faut repartir de A
        # avec 26 + 5 = 31 L, soit 25 L à 2,00 = 50,00 €, et l'on arrive avec
        # la seule réserve, 5 L valant 9,00 € : 50 + 1 − 9 = 42,00 €. Plus cher.
        a = Station(4, 2.00, 0, {"nom": "A"})
        b = Station(20, 1.50, 0, {"nom": "B"})
        plan = optimiser([a, b], 30, 10, 40, 5, valeur_fin=1.80, cout_arret=1.0)
        self.assertAlmostEqual(plan.cout_net, 30.50, places=2)
        self.assertEqual([(x.station.infos["nom"], x.litres) for x in plan.arrets],
                         [("A", 15.0), ("B", 35.0)])
        self.assertTrue(plan.arrets[1].plein)
        self.assertEqual(plan.niveau_final, 30.0)

    def test_le_detour_se_paie_en_carburant(self):
        # Même trajet, mais B impose 2 L de détour (1 L pour y aller, 1 L pour
        # revenir). Pour arriver à la pompe de B avec 5 L, il faut 6 L au
        # point de la route où l'on bifurque, donc repartir de A avec 22 L :
        # 16 L achetés, 32,00 €. En B on remplit : 35 L, 52,50 €, et l'on
        # retrouve la route avec 40 − 1 = 39 L ; il en reste 39 − 10 = 29 à
        # l'arrivée, valant 52,20 €.
        # Coût net : 32,00 + 52,50 + 2 − 52,20 = 34,30 €.
        a = Station(4, 2.00, 0)
        b = Station(20, 1.50, 2)
        plan = optimiser([a, b], 30, 10, 40, 5, valeur_fin=1.80, cout_arret=1.0)
        self.assertAlmostEqual(plan.cout_net, 34.30, places=2)
        self.assertEqual([x.litres for x in plan.arrets], [16.0, 35.0])
        self.assertEqual(plan.niveau_final, 29.0)

    def test_aucun_arret_quand_le_reservoir_suffit(self):
        # 40 L au départ, 30 L de trajet : on arrive avec 10 L ≥ 5. Les
        # stations (1,90) sont plus chères que la valeur à l'arrivée (1,80) :
        # s'y arrêter ne peut que coûter. Coût net : −10 × 1,80 = −18,00 €.
        a = Station(10, 1.90)
        plan = optimiser([a], 30, 40, 50, 5, valeur_fin=1.80, cout_arret=0.0)
        self.assertEqual(plan.arrets, [])
        self.assertAlmostEqual(plan.cout_net, -18.00, places=2)

    def test_station_moins_chere_que_l_arrivee_on_remplit(self):
        # Même situation, mais la station est à 1,60 : chaque litre acheté là
        # en vaut 1,80 à l'arrivée. On arrive en A avec 30 L, on remplit 20 L
        # (32,00 €), il reste 50 − 20 = 30 L à l'arrivée (54,00 €).
        # Coût net : 32,00 + 1,00 − 54,00 = −21,00 €, contre −18,00 sans arrêt.
        a = Station(10, 1.60)
        plan = optimiser([a], 30, 40, 50, 5, valeur_fin=1.80, cout_arret=1.0)
        self.assertAlmostEqual(plan.cout_net, -21.00, places=2)
        self.assertEqual(plan.arrets[0].litres, 20.0)

    def test_le_cout_d_un_arret_dissuade_les_petits_gains(self):
        # Gain possible en remplissant : 20 L × (1,80 − 1,75) = 1,00 €. Avec
        # un arrêt à 1,50 €, mieux vaut passer son chemin.
        a = Station(10, 1.75)
        plan = optimiser([a], 30, 40, 50, 5, valeur_fin=1.80, cout_arret=1.5)
        self.assertEqual(plan.arrets, [])

    def test_le_cout_propre_a_une_station_compte(self):
        # Deux stations au même prix, au même endroit : l'une impose un
        # détour en temps (2 € de cout_fixe). Le plan choisit l'autre.
        lointaine = Station(10, 1.60, 0, {"nom": "loin"}, cout_fixe=2.0)
        proche = Station(10, 1.60, 0, {"nom": "près"})
        plan = optimiser([lointaine, proche], 30, 40, 50, 5, valeur_fin=1.80, cout_arret=1.0)
        self.assertEqual([x.station.infos["nom"] for x in plan.arrets], ["près"])

    def test_trajet_impossible(self):
        # 30 L à parcourir, 10 L au départ, aucune station.
        with self.assertRaises(TrajetImpossible):
            optimiser([], 30, 10, 40, 5, valeur_fin=1.80)

    def test_depart_sous_la_reserve_arrivee_avec_la_reserve(self):
        # 4 L au départ pour un trajet de 3 L : on arriverait avec 1 L, sous
        # la réserve de 5. Il faut s'arrêter, et n'acheter que le nécessaire
        # (le litre restant ne vaut que 1,50 € à l'arrivée) : à la station,
        # après 1 L, on a 3 L ; il faut repartir avec 2 + 5 = 7 L, donc 4 L.
        plan = optimiser([Station(1, 1.80)], 3, 4, 40, 5, valeur_fin=1.50)
        self.assertEqual(plan.arrets[0].litres, 4.0)
        self.assertEqual(plan.niveau_final, 5.0)

    def test_station_hors_de_portee(self):
        # La seule station est après 12 L, on part avec 10 L : inaccessible.
        with self.assertRaises(TrajetImpossible):
            optimiser([Station(12, 1.5)], 30, 10, 40, 5, valeur_fin=1.80)

    def test_depart_sous_la_reserve(self):
        # 4 L au départ, réserve de 5 : on peut rouler sur ce qui reste
        # jusqu'à la première station (2 L plus loin, on y arrive avec 2 L),
        # puis la réserve s'applique de nouveau. Il faut repartir avec
        # 18 + 5 = 23 L pour finir le trajet de 20 L : 21 L achetés.
        # Le litre restant ne vaut que 1,50 € à l'arrivée, contre 1,80 payé :
        # acheter davantage coûterait 0,30 € par litre, on s'en tient donc au
        # strict nécessaire. Coût net : 21 × 1,80 − 5 × 1,50 = 30,30 €.
        a = Station(2, 1.80)
        plan = optimiser([a], 20, 4, 40, 5, valeur_fin=1.50, cout_arret=0.0)
        self.assertEqual(plan.arrets[0].litres, 21.0)
        self.assertEqual(plan.niveau_final, 5.0)
        self.assertAlmostEqual(plan.cout_net, 30.30, places=2)

    def test_reservoir_trop_petit_pour_le_troncon(self):
        # 45 L entre deux stations, réservoir de 40 : impossible.
        stations = [Station(0, 1.5), Station(45, 1.5)]
        with self.assertRaises(TrajetImpossible):
            optimiser(stations, 50, 40, 40, 5, valeur_fin=1.5)

    def test_simuler_retrouve_le_bilan_du_plan(self):
        a = Station(4, 2.00, 0)
        b = Station(20, 1.50, 2, cout_fixe=0.7)
        plan = optimiser([a, b], 30, 10, 40, 5, valeur_fin=1.80, cout_arret=1.0)
        rejoue = simuler([(x.station, x.litres) for x in plan.arrets], 30, 10, 40, 1.80, 1.0)
        self.assertAlmostEqual(rejoue.cout_net, plan.cout_net, places=2)

    def test_simuler_signale_la_panne(self):
        self.assertIsNone(simuler([], 30, 10, 40, 1.80))


def force_brute(stations, total, depart, reservoir, reserve, valeur_fin, cout_arret):
    """Essaie toutes les quantités entières possibles à chaque station.

    Écrit indépendamment de l'optimiseur, à partir des seules règles : ne
    jamais descendre sous la réserve (ou, si l'on part en dessous, sous zéro
    jusqu'au premier arrêt), arriver avec la réserve, ne jamais dépasser le
    réservoir. Les données sont
    entières et les détours pairs : l'optimum est alors atteint en litres
    entiers, ce qui rend la comparaison exacte.
    """
    stations = sorted(stations, key=lambda s: s.consomme_avant)
    plancher_initial = reserve if depart >= reserve else 0
    meilleur = math.inf
    for quantites in itertools.product(range(reservoir + 1), repeat=len(stations)):
        niveau, position, cout, arrete, possible = depart, 0, 0.0, False, True
        for s, q in zip(stations, quantites):
            niveau -= s.consomme_avant - position
            position = s.consomme_avant
            plancher = reserve if arrete else plancher_initial
            if niveau < plancher:
                possible = False
                break
            if q == 0:
                continue
            a_la_pompe = niveau - s.detour_litres / 2
            if a_la_pompe < plancher or a_la_pompe + q > reservoir:
                possible = False
                break
            cout += q * s.prix + cout_arret + s.cout_fixe
            niveau = a_la_pompe + q - s.detour_litres / 2
            arrete = True
            if niveau < reserve:
                possible = False
                break
        if not possible:
            continue
        niveau -= total - position
        if niveau < reserve:
            continue
        meilleur = min(meilleur, cout - valeur_fin * niveau)
    return meilleur


class ComparaisonAvecLEssaiExhaustif(unittest.TestCase):
    """Sur de petits trajets tirés au hasard, l'optimum doit être le même."""

    def test_trajets_au_hasard(self):
        hasard = random.Random(20261220)
        verifies = impossibles = 0
        for _ in range(60):
            reservoir, reserve = 12, 2
            total = hasard.randint(6, 26)
            depart = hasard.randint(0, reservoir)
            stations = [
                Station(hasard.randint(0, total), round(hasard.uniform(1.50, 2.00), 2),
                        hasard.choice([0, 0, 2]), cout_fixe=hasard.choice([0.0, 0.0, 0.4]))
                for _ in range(hasard.randint(1, 4))
            ]
            valeur_fin = round(hasard.uniform(1.40, 2.10), 2)
            cout_arret = hasard.choice([0.0, 0.5, 1.0])
            attendu = force_brute(stations, total, depart, reservoir, reserve,
                                  valeur_fin, cout_arret)
            if math.isinf(attendu):
                with self.assertRaises(TrajetImpossible):
                    optimiser(stations, total, depart, reservoir, reserve, valeur_fin, cout_arret)
                impossibles += 1
                continue
            plan = optimiser(stations, total, depart, reservoir, reserve, valeur_fin, cout_arret)
            self.assertAlmostEqual(plan.cout_net, attendu, places=6,
                                   msg=f"{stations} total={total} depart={depart}")
            verifies += 1
        # Le tirage doit couvrir les deux issues, sans quoi le test ne prouve rien.
        self.assertGreater(verifies, 20)
        self.assertGreater(impossibles, 0)


class Precision(unittest.TestCase):
    def test_pas_au_dixieme(self):
        self.assertAlmostEqual(PAS_LITRES, 0.1)

    def test_quantites_decimales(self):
        # Rien n'est entier ici : 3,7 L à parcourir jusqu'à la station, 9,35 L
        # au total. Départ 4,2 L, réserve 0,5. On arrive à la station avec
        # 0,5 L ; il faut repartir avec 5,65 + 0,5 = 6,15 L, arrondi au
        # dixième supérieur côté sécurité par le calcul en pas : 5,7 L achetés
        # (le dixième le plus proche de 5,65 qui respecte la réserve).
        plan = optimiser([Station(3.7, 1.9)], 9.35, 4.2, 40, 0.5, valeur_fin=1.0)
        self.assertEqual(len(plan.arrets), 1)
        self.assertGreaterEqual(plan.niveau_final, 0.5)
        self.assertLessEqual(plan.arrets[0].litres, 5.8)


if __name__ == "__main__":
    unittest.main()
