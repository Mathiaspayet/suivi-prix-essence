"""Où s'arrêter, et combien mettre : le calcul du plan de ravitaillement.

Le problème
-----------
On parcourt un trajet connu. Des stations jalonnent la route, chacune avec son
prix et le détour qu'elle impose. On part avec un certain niveau dans le
réservoir. À chaque station, on peut passer son chemin ou s'arrêter et mettre
la quantité de son choix. Il faut :

- ne jamais descendre sous la **réserve de sécurité** ;
- ne jamais dépasser la **capacité du réservoir** ;
- payer le moins possible.

« Payer le moins possible » demande une précision. Ce qui reste dans le
réservoir à l'arrivée n'est pas perdu : il servira plus tard, et il aurait
fallu l'acheter de toute façon. On le compte donc à sa **valeur** — le prix
auquel on referait le plein près du point d'arrivée. Sans cette règle, le
calcul conseillerait d'arriver à sec ; avec elle, il dit s'il vaut mieux
rapporter du carburant bon marché de la route, ou arriver presque vide parce
qu'on le trouvera moins cher sur place.

Chaque arrêt a aussi un **coût fixe** (le temps perdu, exprimé en euros) : sans
lui, le calcul conseillerait de s'arrêter pour gagner trois centimes.

La méthode : la programmation dynamique
---------------------------------------
Essayer toutes les combinaisons est hors de portée : avec trente stations et
six cents niveaux de remplissage possibles, il y en aurait plus que d'atomes
dans l'univers. L'astuce consiste à remarquer qu'en arrivant à une station
avec, disons, 23,4 litres, peu importe *comment* on y est parvenu : seul compte
ce que cela a coûté. Il suffit donc de retenir, pour chaque niveau possible, la
façon la moins chère d'y arriver — six cents nombres par station, et non des
milliards de combinaisons. On avance ainsi de station en station, puis on
remonte le fil à la fin pour retrouver les arrêts qui ont mené à l'optimum.

Le résultat est **exact** à la précision du dixième de litre près : aucune
autre façon de faire ne coûte moins cher, pour les prix et détours fournis.
Les tests le vérifient en comparant, sur de petits trajets, avec l'essai
systématique de toutes les combinaisons.

Tout est exprimé en litres
--------------------------
Ce module ne connaît ni les kilomètres ni les routes. On lui donne, pour chaque
station, la quantité de carburant consommée depuis le départ pour arriver à
son niveau sur la route (« consommé_avant ») et le carburant brûlé par le
détour. C'est l'appelant qui convertit les distances en litres selon le type
de route : le calcul reste ainsi simple à vérifier à la main.
"""
from dataclasses import dataclass, field
import math

import numpy as np

# Précision du calcul : le dixième de litre. Plus fin n'aurait aucun sens —
# aucun pistolet ne s'arrête au centilitre près — et rendrait le calcul plus
# long sans rien changer au conseil.
PAS_LITRES = 0.1

INFINI = math.inf


class TrajetImpossible(ValueError):
    """Aucun plan ne permet d'arriver sans entamer la réserve."""


@dataclass
class Station:
    """Une station sur le trajet, vue par le calcul.

    - consomme_avant : litres consommés depuis le départ jusqu'au point de la
      route où l'on bifurque vers la station ;
    - prix : euros par litre ;
    - detour_litres : carburant brûlé pour aller à la station et revenir sur
      la route (zéro pour une station au bord de la route) ;
    - cout_fixe : ce que coûte en plus un arrêt à cette station précise, en
      euros — le temps du détour, typiquement. S'ajoute au coût commun de tout
      arrêt ;
    - infos : tout ce que l'appelant veut retrouver dans le résultat (nom,
      position…), sans que le calcul s'en serve.
    """
    consomme_avant: float
    prix: float
    detour_litres: float = 0.0
    infos: dict = field(default_factory=dict)
    cout_fixe: float = 0.0


@dataclass
class Arret:
    """Un arrêt du plan retenu.

    Les quantités et niveaux sont arrondis au dixième de litre, pour
    l'affichage. Le compte, lui, se fait sur « litres_servis » : un plein se
    paie au centilitre près, ce que le pistolet a réellement servi.
    """
    station: Station
    litres: float          # quantité à mettre (au dixième)
    niveau_arrivee: float  # dans le réservoir en arrivant à la pompe
    niveau_depart: float   # en repartant de la pompe
    plein: bool            # le réservoir est-il rempli à ras ?
    servis: float = None   # quantité exacte, si elle diffère de « litres »

    @property
    def litres_servis(self):
        return self.litres if self.servis is None else self.servis

    @property
    def cout(self):
        return self.litres_servis * self.station.prix

    def cout_arret(self, cout_commun):
        return cout_commun + self.station.cout_fixe


@dataclass
class Plan:
    """Le plan de ravitaillement et son bilan."""
    arrets: list
    niveau_final: float      # litres restant à l'arrivée
    depense: float           # euros payés à la pompe
    cout_arrets: float       # coût des arrêts : temps d'arrêt et de détour
    valeur_restant: float    # ce que vaut le carburant restant à l'arrivée
    # Coût réel du trajet : ce qu'on paie, plus le temps des arrêts, moins ce
    # qu'on rapporte dans le réservoir. C'est ce chiffre que le calcul rend
    # le plus petit possible, et c'est lui qu'on compare d'un plan à l'autre.
    cout_net: float


def _indice(litres):
    """Convertit des litres en nombre de pas, au plus proche."""
    return int(round(litres / PAS_LITRES))


def optimiser(stations, consommation_totale, niveau_depart, reservoir, reserve,
              valeur_fin, cout_arret=0.0):
    """Calcule le plan de ravitaillement le moins cher.

    Paramètres (litres et euros) :
    - stations : liste de Station, dans n'importe quel ordre ;
    - consommation_totale : litres consommés par le trajet entier, sans détour ;
    - niveau_depart : litres dans le réservoir au départ ;
    - reservoir : capacité du réservoir ;
    - reserve : niveau sous lequel on refuse de descendre ;
    - valeur_fin : euros par litre restant à l'arrivée ;
    - cout_arret : coût fixe d'un arrêt, en euros.

    **Départ déjà sous la réserve.** Si l'on part avec moins que la réserve,
    exiger de ne jamais descendre en dessous rendrait tout trajet impossible.
    On autorise alors à rouler sur ce qu'il reste jusqu'au premier arrêt, à
    condition de ne pas tomber à sec, puis la réserve s'applique de nouveau.
    L'arrivée, elle, exige toujours la réserve : on ne conseille pas de finir
    un trajet sur les vapeurs d'essence au motif qu'on l'a commencé ainsi.

    Lève TrajetImpossible si aucun plan ne convient.
    """
    if reservoir <= 0 or reserve < 0 or reserve >= reservoir:
        raise ValueError("Réservoir et réserve incohérents.")
    if niveau_depart < 0 or niveau_depart > reservoir + 1e-9:
        raise ValueError("Le niveau de départ doit être compris entre 0 et la capacité du réservoir.")

    stations = sorted(
        (s for s in stations if s.consomme_avant <= consommation_totale + 1e-9),
        key=lambda s: s.consomme_avant,
    )
    K = _indice(reservoir)
    R = _indice(reserve)
    D = _indice(niveau_depart)
    # Seuil à respecter tant qu'on ne s'est pas encore arrêté (voir plus haut).
    plancher_initial = R if D >= R else 0
    niveaux = np.arange(K + 1)

    # Position de chaque station en pas, arrondie depuis le cumul plutôt que
    # tronçon par tronçon : les erreurs d'arrondi ne s'additionnent pas.
    positions = [min(_indice(s.consomme_avant), _indice(consommation_totale))
                 for s in stations]
    fin = _indice(consommation_totale)

    # « dejà » : coût minimal pour arriver avec chaque niveau, sachant qu'on
    # s'est déjà arrêté au moins une fois. Le cas « jamais arrêté » ne compte
    # qu'un seul niveau possible (celui du départ, moins la consommation) et
    # se traite à part.
    deja = np.full(K + 1, INFINI)
    origines = []  # pour chaque station : d'où vient chaque niveau en repartant
    position_prec = 0

    for station, position in zip(stations, positions):
        # 1. Rouler jusqu'à la station : chaque niveau baisse de la consommation.
        ecart = position - position_prec
        if ecart > 0:
            decale = np.full(K + 1, INFINI)
            if ecart <= K:
                decale[: K + 1 - ecart] = deja[ecart:]
            deja = decale
        deja[:R] = INFINI
        position_prec = position

        d = _indice(station.detour_litres)
        aller, retour = (d + 1) // 2, d // 2  # moitié du détour à l'aller, moitié au retour
        prix_pas = station.prix * PAS_LITRES
        cout_ici = cout_arret + station.cout_fixe

        # 2a. S'arrêter alors qu'on s'était déjà arrêté avant.
        #     En arrivant avec f, on repart (de retour sur la route) avec
        #     h = f − d + q, où q > 0 est la quantité achetée. Coût :
        #     deja[f] + prix × q + arrêt = (deja[f] − prix × f) + prix × (h + d) + arrêt.
        #     Pour chaque h, le meilleur f est le minimum, parmi les f ≤ h + d − 1,
        #     de (deja[f] − prix × f) : un minimum cumulé, calculé d'un seul passage.
        pompe_ok = niveaux - aller >= R
        a_minimiser = np.where(pompe_ok, deja - prix_pas * niveaux, INFINI)
        minimum_cumule = np.minimum.accumulate(a_minimiser)
        meilleur_f = _argmin_cumule(a_minimiser)
        borne = np.clip(niveaux + d - 1, -1, K)
        valide = (borne >= 0) & (niveaux >= R) & (niveaux + retour <= K)
        borne_sure = np.clip(borne, 0, K)
        arret = np.where(valide, minimum_cumule[borne_sure] + prix_pas * (niveaux + d) + cout_ici, INFINI)
        origine_arret = np.where(valide, meilleur_f[borne_sure], -1)

        # 2b. S'arrêter pour la première fois.
        jamais = D - position
        if jamais - aller >= plancher_initial:
            q = niveaux - jamais + d
            ok = (q >= 1) & (niveaux >= R) & (niveaux + retour <= K)
            premier = np.where(ok, prix_pas * q + cout_ici, INFINI)
            mieux = premier < arret - 1e-12
            arret = np.where(mieux, premier, arret)
            origine_arret = np.where(mieux, -2, origine_arret)

        # 3. Garder, pour chaque niveau, le meilleur choix entre passer et s'arrêter.
        #    À égalité, on préfère passer : un arrêt inutile n'est pas un conseil.
        s_arreter = arret < deja - 1e-9
        origines.append(np.where(s_arreter, origine_arret, -1))
        deja = np.where(s_arreter, arret, deja)

    # 4. Rouler jusqu'à l'arrivée et compter la valeur de ce qui reste.
    ecart = fin - position_prec
    final = np.full(K + 1, INFINI)
    if ecart <= K:
        final[: K + 1 - ecart] = deja[ecart:]
    final[:R] = INFINI
    valeur_pas = valeur_fin * PAS_LITRES
    bilan = final - valeur_pas * niveaux

    meilleur_niveau = int(np.argmin(bilan))
    meilleur_cout = bilan[meilleur_niveau]
    reste_sans_arret = D - fin
    cout_sans_arret = (-valeur_pas * reste_sans_arret
                       if reste_sans_arret >= R else INFINI)

    if not math.isfinite(meilleur_cout) and not math.isfinite(cout_sans_arret):
        raise TrajetImpossible(
            "Aucune combinaison d'arrêts ne permet d'arriver sans entamer la réserve."
        )

    if cout_sans_arret <= meilleur_cout + 1e-9:
        return _bilan([], reste_sans_arret * PAS_LITRES, valeur_fin, cout_arret)

    # 5. Remonter le fil, de l'arrivée vers le départ.
    arrets = []
    niveau = meilleur_niveau + ecart  # niveau en repartant de la dernière station
    for i in range(len(stations) - 1, -1, -1):
        station, position = stations[i], positions[i]
        origine = int(origines[i][niveau])
        d = _indice(station.detour_litres)
        aller = (d + 1) // 2
        if origine == -1:
            arrivee = niveau
        else:
            arrivee = (D - position) if origine == -2 else origine
            q = niveau - arrivee + d
            a_la_pompe = arrivee - aller
            arrets.append(Arret(
                station=station,
                litres=round(q * PAS_LITRES, 1),
                niveau_arrivee=round(a_la_pompe * PAS_LITRES, 1),
                niveau_depart=round((a_la_pompe + q) * PAS_LITRES, 1),
                plein=a_la_pompe + q >= K,
            ))
            if origine == -2:
                break
        if i > 0:
            niveau = arrivee + (position - positions[i - 1])
    arrets.reverse()
    return _bilan(arrets, meilleur_niveau * PAS_LITRES, valeur_fin, cout_arret)


def _argmin_cumule(valeurs):
    """Pour chaque position i, l'indice du minimum de valeurs[0..i].

    À égalité, le premier indice l'emporte ; tant qu'aucune valeur n'est
    finie, l'indice vaut −1. Calcul d'un seul passage, sans boucle Python :
    on repère les positions qui battent le minimum précédent, puis chacune
    reste « la meilleure » jusqu'à la suivante.
    """
    valeurs = np.asarray(valeurs, dtype=float)
    if len(valeurs) == 0:
        return np.zeros(0, dtype=int)
    precedent = np.concatenate(([INFINI], np.minimum.accumulate(valeurs)[:-1]))
    record = valeurs < precedent
    return np.maximum.accumulate(np.where(record, np.arange(len(valeurs)), -1))


def _bilan(arrets, niveau_final, valeur_fin, cout_arret):
    """Le bilan d'un plan, compté sur les litres exacts : ce qui est payé est
    ce qui entre dans le réservoir, et le restant est valorisé au litre près.
    La dépense est la somme de ce qui est débité à chaque pompe, au centime."""
    depense = sum(round(a.cout, 2) for a in arrets)
    cout_arrets = sum(a.cout_arret(cout_arret) for a in arrets)
    valeur_restant = niveau_final * valeur_fin
    return Plan(
        arrets=arrets,
        niveau_final=round(niveau_final, 1),
        depense=round(depense, 2),
        cout_arrets=round(cout_arrets, 2),
        valeur_restant=round(valeur_restant, 2),
        cout_net=round(depense + cout_arrets - valeur_restant, 2),
    )


def simuler(arrets_choisis, consommation_totale, niveau_depart, reservoir,
            valeur_fin, cout_arret=0.0):
    """Bilan d'un plan imposé : liste de (Station, litres) dans l'ordre du trajet.

    Sert à chiffrer les façons de faire habituelles, et à recompter les plans
    du calcul optimal, au litre exact : tous sont ainsi comparés avec la même
    comptabilité. Renvoie None si le plan tombe en panne sèche — à un
    demi-décilitre près, la précision du calcul optimal : un plan que ce
    calcul juge faisable doit pouvoir être recompté.
    """
    niveau = niveau_depart
    consomme = 0.0
    arrets = []
    for station, litres in arrets_choisis:
        niveau -= station.consomme_avant - consomme
        consomme = station.consomme_avant
        if niveau < -PAS_LITRES / 2:
            return None
        if litres <= 0:
            continue
        a_la_pompe = niveau - station.detour_litres / 2
        if a_la_pompe < -PAS_LITRES / 2:
            return None
        # « Faire le plein » se demande en passant la capacité du réservoir :
        # on ne met que ce qui rentre. Un réservoir déjà plein (à moins d'un
        # demi-décilitre près, ce que le pistolet ne sait pas servir) ne
        # justifie aucun arrêt, donc aucun détour.
        litres = min(litres, reservoir - a_la_pompe)
        if litres < 0.05:
            continue
        arrets.append(Arret(
            station=station, litres=round(litres, 1),
            niveau_arrivee=round(max(a_la_pompe, 0.0), 1),
            niveau_depart=round(a_la_pompe + litres, 1),
            plein=a_la_pompe + litres >= reservoir - 1e-6,
            servis=litres,
        ))
        niveau = a_la_pompe + litres - station.detour_litres / 2
    niveau -= consommation_totale - consomme
    if niveau < -PAS_LITRES / 2:
        return None
    return _bilan(arrets, max(niveau, 0.0), valeur_fin, cout_arret)
