"""Préparer un trajet : itinéraire, stations du chemin, plan de ravitaillement.

C'est ici que les pièces s'assemblent :

1. l'itinéraire (aller, et retour s'il y a lieu) est demandé à l'IGN ;
2. les stations proches du tracé sont tirées de la base, puis leurs prix
   rafraîchis en direct auprès du flux officiel — un prix de la veille peut
   avoir bougé, et une station peut être en rupture ;
3. la consommation est calculée tronçon par tronçon, selon la vitesse ;
4. le plan est calculé plusieurs fois, avec plusieurs façons de compter le
   temps : de « chaque centime compte » à « je suis pressé ». Le détour exact
   de chaque station retenue est mesuré sur la route (voir
   « _optimiser_en_affinant ») ;
5. votre habitude — faire le plein avant de partir — est chiffrée elle aussi.
   Tous les plans sont recomptés au litre près, avec la même comptabilité.
   Le plan conseillé est celui qui coûte le moins selon les réglages de la
   page, argent et temps confondus ; l'habitude sert de référence. On ne garde
   que les options qui valent la peine (voir « _choisir_options »), chacune
   avec son économie, son nombre d'arrêts et son détour en kilomètres et en
   minutes.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import datetime as dt
import math
import statistics

import httpx
import numpy as np

from carburants import base, config
from carburants.trajet import acces, couloir, itineraire, optimisation

# Stations dont le prix n'a pas été mis à jour depuis plus longtemps que cela :
# probablement fermées ou abandonnées. Une station en activité change son prix
# plusieurs fois par mois.
JOURS_PRIX_PERIME = 30

# Rayon autour du point d'arrivée pour estimer le prix « habituel » sur place,
# qui donne sa valeur au carburant restant dans le réservoir.
RAYON_PRIX_ARRIVEE_KM = 10

# Détours mesurés au plus, pour tout le calcul, et tours d'affinage des
# options autres que le plan conseillé (lui est affiné jusqu'au bout).
DETOURS_MESURES_MAX = 40
TOURS_AFFINAGE = 8

# Les façons de faire habituelles se ravitaillent quand la jauge descend sous
# le quart du réservoir, sans détour notable.
SEUIL_HABITUDE = 0.25
DETOUR_HABITUDE_KM = 1.0
# Personne ne passe à la pompe avant de partir pour moins de deux litres.
PLEIN_DEPART_MINI_L = 2.0

# Les habitudes, dans l'ordre où l'on cherche la référence : la première qui
# a un sens pour le trajet (une station près du départ, pour la première).
HABITUDES = [
    ("Plein avant de partir",
     "le plein à la station la moins chère près du départ, puis le plein au besoin sur la route",
     True),
    ("Au fil de la route",
     "le plein dans la première station du chemin quand la jauge passe sous le quart",
     False),
]

# Les autres options : le même calcul, avec d'autres façons de compter le
# temps. Chaque couple donne le coût d'un arrêt (en euros) et la valeur d'une
# heure de détour (en euros de l'heure), du conducteur pour qui chaque centime
# compte au conducteur pressé.
VARIANTES_TEMPS = [(0.5, 4.0), (1.0, 8.0), (4.0, 30.0), (12.0, 100.0), (40.0, 300.0)]

# Le temps qu'une option fait perdre : ses minutes de détour, plus cinq
# minutes par arrêt (se garer, faire le plein, payer). Une option qui prend
# plus de temps n'est proposée que si elle rapporte au moins ECONOMIE_MINIMALE
# de plus qu'une option plus rapide. Au plus quatre options, en plus de la
# référence.
MINUTES_PAR_ARRET = 5
ECONOMIE_MINIMALE = 0.30
OPTIONS_MAX = 4

# En deçà de cinq centimes d'écart avec l'habitude, on parle de même prix :
# c'est l'ordre de grandeur des arrondis au dixième de litre.
SEUIL_MEME_PRIX = 0.05


class ParametresInvalides(ValueError):
    """Un réglage du véhicule ou du trajet n'a pas de sens."""


def _verifier(vehicule):
    if not 10 <= vehicule["reservoir_l"] <= 200:
        raise ParametresInvalides("La capacité du réservoir doit être comprise entre 10 et 200 litres.")
    if not 0 <= vehicule["reserve_l"] < vehicule["reservoir_l"] / 2:
        raise ParametresInvalides("La réserve doit être positive et inférieure à la moitié du réservoir.")
    for cle in ("conso_route", "conso_voie_rapide"):
        if not 2 <= vehicule[cle] <= 30:
            raise ParametresInvalides("Une consommation doit être comprise entre 2 et 30 litres aux 100 km.")
    if not 0 <= vehicule["niveau_depart_l"] <= vehicule["reservoir_l"]:
        raise ParametresInvalides("Le niveau de départ doit être compris entre 0 et la capacité du réservoir.")


# --- Stations et prix -------------------------------------------------------

def _stations_de_la_zone(itineraires, carburant, marge_km):
    """Stations de la base situées dans le rectangle qui englobe le trajet."""
    tous = np.vstack([i.points for i in itineraires])
    lat_min, lat_max = tous[:, 0].min(), tous[:, 0].max()
    lon_min, lon_max = tous[:, 1].min(), tous[:, 1].max()
    marge_lat = marge_km / couloir.KM_PAR_DEGRE_LAT
    marge_lon = marge_km / (couloir.KM_PAR_DEGRE_LON_EQUATEUR
                            * math.cos(math.radians(max(abs(lat_min), abs(lat_max)))))
    with base.connexion() as cx:
        date = cx.execute(
            "SELECT MAX(date) FROM prix_station WHERE carburant = ?", (carburant,)
        ).fetchone()[0]
        if not date:
            return [], None
        lignes = cx.execute(
            """SELECT s.id, s.adresse, s.ville, s.code_postal, s.enseigne, s.latitude,
                      s.longitude, s.sur_autoroute, p.prix
               FROM station s JOIN prix_station p ON p.station_id = s.id
               WHERE p.carburant = ? AND p.date = ?
                 AND s.latitude BETWEEN ? AND ? AND s.longitude BETWEEN ? AND ?""",
            (carburant, date, lat_min - marge_lat, lat_max + marge_lat,
             lon_min - marge_lon, lon_max + marge_lon),
        ).fetchall()
    return [dict(l) for l in lignes], date


def prix_en_direct(identifiants, carburant):
    """Prix actuels d'une liste de stations, demandés au flux officiel.

    Renvoie {identifiant: {"prix", "maj", "indisponible"}}. Le flux limite
    chaque réponse à cent stations : on procède par paquets. Une panne du flux
    n'est pas bloquante — on garde alors les prix du dernier relevé.
    """
    from carburants.sources.stations import CHAMPS_PRIX

    champ = CHAMPS_PRIX[carburant]
    prefixe = champ.replace("_prix", "")
    resultats = {}
    identifiants = [str(i) for i in identifiants if str(i).isdigit()]
    for debut in range(0, len(identifiants), 100):
        paquet = identifiants[debut:debut + 100]
        reponse = httpx.get(config.URL_FLUX_INSTANTANE, params={
            "where": f"id in ({','.join(paquet)})",
            "select": f"id,{champ},{prefixe}_maj,carburants_indisponibles",
            "limit": 100,
        }, timeout=30.0)
        reponse.raise_for_status()
        for e in reponse.json().get("results", []):
            indisponibles = e.get("carburants_indisponibles") or []
            if isinstance(indisponibles, str):
                indisponibles = [x.strip() for x in indisponibles.split(";")]
            resultats[str(e["id"])] = {
                "prix": e.get(champ),
                "maj": e.get(f"{prefixe}_maj"),
                "indisponible": carburant in indisponibles,
            }
    return resultats


def _prix_de_reference(lat, lon, carburant, candidats):
    """Prix auquel on referait le plein près du point d'arrivée.

    Celui de la station la moins chère dans un rayon de dix kilomètres : c'est
    là qu'on irait. C'est aussi le choix prudent. Une valeur plus haute
    pousserait le calcul à conseiller de rapporter du carburant de la route,
    au motif qu'il coûterait plus cher sur place ; avec le prix le plus bas
    des environs, il ne le conseille que si l'économie est réelle. À défaut de
    station, la médiane des prix du trajet.
    """
    from carburants.sources.stations import stations_autour

    proches = stations_autour(lat, lon, carburant, rayon_km=RAYON_PRIX_ARRIVEE_KM,
                              limite=1, tri="prix")
    if proches and proches[0].get("prix"):
        p = proches[0]
        return round(p["prix"], 3), (
            f"prix de la station la moins chère à moins de {RAYON_PRIX_ARRIVEE_KM} km "
            f"de l'arrivée ({p.get('enseigne') or 'station'} de {p.get('ville') or '?'})"
        )
    prix = [c["prix"] for c in candidats if c.get("prix")]
    if prix:
        return round(statistics.median(prix), 3), "médiane des prix relevés le long du trajet"
    raise ParametresInvalides("Aucun prix connu pour estimer la valeur du carburant à l'arrivée.")


# --- Consommation -----------------------------------------------------------

class Consommation:
    """Litres consommés depuis le départ, à n'importe quel kilomètre du trajet.

    Le trajet complet enchaîne les tronçons de l'aller, les kilomètres roulés
    sur place, puis ceux du retour. Chaque tronçon consomme selon sa vitesse.
    """

    def __init__(self, itineraires, conso_route, conso_voie_rapide, km_sur_place=0.0):
        bornes_km, bornes_l = [0.0], [0.0]
        self.departs_km = []
        for n, it in enumerate(itineraires):
            if n == 1 and km_sur_place > 0:
                bornes_km.append(bornes_km[-1] + km_sur_place)
                bornes_l.append(bornes_l[-1] + km_sur_place * conso_route / 100)
            self.departs_km.append(bornes_km[-1])
            longueurs = np.diff(it.cumul_km)
            taux = np.where(it.rapide, conso_voie_rapide, conso_route) / 100
            km = bornes_km[-1] + np.cumsum(longueurs)
            litres = bornes_l[-1] + np.cumsum(longueurs * taux)
            bornes_km.extend(km.tolist())
            bornes_l.extend(litres.tolist())
        self.km = np.array(bornes_km)
        self.litres = np.array(bornes_l)
        self.conso_route = conso_route

    @property
    def total_km(self):
        return float(self.km[-1])

    @property
    def total_litres(self):
        return float(self.litres[-1])

    def a(self, km):
        return float(np.interp(km, self.km, self.litres))


# --- Le plan ----------------------------------------------------------------

def _candidats(itineraires, stations_zone, detour_max_km, conso):
    """Les stations accessibles depuis chaque sens du trajet, avec leur position."""
    candidats = []
    if not stations_zone:
        return candidats
    lats = [s["latitude"] for s in stations_zone]
    lons = [s["longitude"] for s in stations_zone]
    for sens, it in enumerate(itineraires):
        projections = couloir.projeter(it, lats, lons, ecart_maxi_km=max(detour_max_km / 2, 0.7))
        for s, proj in zip(stations_zone, projections):
            if proj is None:
                continue
            accessible, detour_km, exact = couloir.accessibilite(it, proj, bool(s["sur_autoroute"]))
            if not accessible or detour_km > detour_max_km:
                continue
            candidat = {
                **s,
                "sens": sens,
                "km_sens": proj.position_km,
                "km": conso.departs_km[sens] + proj.position_km,
                "ecart_km": proj.ecart_km,
                "voie_rapide": bool(it.rapide[proj.troncon] or it.autoroute[proj.troncon]),
                "detour_km": detour_km,
                "detour_min": None,
                "detour_exact": exact,
            }
            candidat["acces"] = _bornes(it, candidat, _fenetre(candidat))
            candidats.append(candidat)
    return candidats


# Portion de route prise de part et d'autre d'une station pour mesurer son
# détour. Sur voie rapide, elle est large : pour rejoindre une station proche
# à vol d'oiseau, il faut souvent sortir à l'échangeur précédent et reprendre
# l'autoroute au suivant. Quand le chemin de la station commence ou finit au
# bord de cette portion, on la double (deux fois au plus, sans dépasser
# FENETRE_MAX_KM) : le meilleur chemin pouvait commencer plus tôt.
FENETRE_VOIE_RAPIDE_KM = 20.0
FENETRE_MAX_KM = 80.0
ELARGISSEMENTS_MAX = 2
COMMUN_MINI_KM = 0.3


def _fenetre(candidat):
    if candidat["voie_rapide"]:
        return FENETRE_VOIE_RAPIDE_KM
    return 3.0 + 2 * candidat["ecart_km"]


def _bornes(it, candidat, fenetre):
    """Les deux points de la route qui encadrent la station pour en mesurer le
    détour, et leur position (en km depuis le début de ce sens du trajet).
    La page s'en sert pour demander le chemin de la station."""
    avant_km = max(candidat["km_sens"] - fenetre, 0.0)
    apres_km = min(candidat["km_sens"] + fenetre, float(it.cumul_km[-1]))
    return {
        "avant": [round(x, 6) for x in it.point_a(avant_km)],
        "apres": [round(x, 6) for x in it.point_a(apres_km)],
        "avant_km": round(avant_km, 3),
        "apres_km": round(apres_km, 3),
        "eviter_autoroutes": bool(getattr(it, "eviter_autoroutes", False)),
        # Où la station se trouve vraiment (voir acces.point_de_la_station) :
        # son adresse, quand ses coordonnées sont approximatives ; sinon, au
        # bord d'une voie rapide, hors aire, la route ordinaire la plus proche.
        "accrocher": bool(candidat["voie_rapide"] and not candidat.get("sur_autoroute")),
        "adresse": _adresse(candidat),
    }


def _adresse(candidat):
    return " ".join(str(candidat.get(cle) or "").strip()
                    for cle in ("adresse", "code_postal", "ville")).strip()


def _mesurer_detour(itineraires, candidat):
    """Détour réel d'une station, mesuré sur la route.

    On prend deux points du trajet encadrant la station, puis on compare le
    trajet qui passe par la station au trajet direct entre ces deux points
    (voir acces.py). Si le chemin de la station quitte la route dès le
    premier point, ou ne la retrouve qu'au second, la portion était trop
    courte : on recommence sur une portion deux fois plus longue.

    Renvoie le détour en km et en minutes, et les deux points retenus.
    """
    it = itineraires[candidat["sens"]]
    fenetre = _fenetre(candidat)
    bornes = _bornes(it, candidat, fenetre)
    with ThreadPoolExecutor(max_workers=1) as fond:
        # Le trajet direct ne dépend pas de la station : on le demande
        # pendant qu'on situe celle-ci (acces.calculer en attendra la réponse
        # au lieu de le redemander).
        fond.submit(itineraire.reponse, bornes["avant"], bornes["apres"],
                    eviter_autoroutes=bornes["eviter_autoroutes"])
        station = acces.point_de_la_station((candidat["latitude"], candidat["longitude"]),
                                            bornes["adresse"], bornes["accrocher"])
        for _ in range(ELARGISSEMENTS_MAX + 1):
            bornes = _bornes(it, candidat, fenetre)
            detour = acces.calculer(bornes["avant"], station, bornes["apres"],
                                    bornes["eviter_autoroutes"], details=False)
            trop_court = ((detour.commun_avant_km < COMMUN_MINI_KM and bornes["avant_km"] > 0)
                          or (detour.commun_apres_km < COMMUN_MINI_KM
                              and bornes["apres_km"] < float(it.cumul_km[-1])))
            if not trop_court or fenetre >= FENETRE_MAX_KM:
                break
            fenetre = min(2 * fenetre, FENETRE_MAX_KM)
    return detour.km, detour.minutes, bornes


# Vitesse supposée sur un détour dont on n'a pas encore mesuré la durée. Elle
# est volontairement haute : la durée estimée reste ainsi en deçà de la vraie,
# ce qui préserve le raisonnement de « _optimiser_en_affinant ».
VITESSE_DETOUR_ESTIME = 60.0


def _minutes_detour(candidat):
    """Durée du détour : mesurée si possible, sinon estimée (par défaut)."""
    minutes = candidat.get("detour_min")
    if minutes is None:
        minutes = candidat["detour_km"] / VITESSE_DETOUR_ESTIME * 60
    return minutes


def _vers_station(candidat, conso, valeur_temps_h):
    return optimisation.Station(
        consomme_avant=conso.a(candidat["km"]),
        prix=candidat["prix"],
        detour_litres=candidat["detour_km"] * conso.conso_route / 100,
        infos=candidat,
        cout_fixe=_minutes_detour(candidat) * valeur_temps_h / 60,
    )


class _Mesureur:
    """Mesure les détours sur la route, dans la limite de DETOURS_MESURES_MAX.

    La limite vaut pour tout le calcul : plan conseillé, autres options et
    habitude puisent dans la même enveloppe. Ce qui est demandé en premier est
    mesuré en premier : on commence toujours par le plan conseillé.
    """

    def __init__(self, itineraires, avertissements):
        self.itineraires = itineraires
        self.avertissements = avertissements
        self.faites = 0

    def mesurer(self, candidats):
        """Mesure ceux qui ne l'ont pas encore été. Renvoie le nombre de mesures faites."""
        a_faire = []
        for c in candidats:
            if not c["detour_exact"] and not any(c is x for x in a_faire):
                a_faire.append(c)
        a_faire = a_faire[:max(0, DETOURS_MESURES_MAX - self.faites)]
        if not a_faire:
            return 0
        with ThreadPoolExecutor(max_workers=4) as executeur:
            resultats = list(executeur.map(
                lambda c: _essayer_mesure(self.itineraires, c), a_faire))
        self.faites += len(a_faire)
        for candidat, resultat in zip(a_faire, resultats):
            candidat["detour_exact"] = True
            if resultat is None:
                candidat["detour_estime"] = True
                if "détour" not in " ".join(self.avertissements):
                    self.avertissements.append(
                        "Certains détours n'ont pu être mesurés sur la route : ils sont estimés.")
                continue
            candidat["detour_km"], candidat["detour_min"], *bornes = resultat
            if bornes:
                candidat["acces"] = bornes[0]
        return len(a_faire)


def _optimiser_en_affinant(candidats, conso, vehicule, valeur_fin, variantes,
                           detour_max_km, mesureur, tours):
    """Calcule un plan par façon de compter le temps, en mesurant les détours.

    variantes : liste de couples (coût d'un arrêt, valeur d'une heure de
    détour). tours : nombre maximal de tours de mesure (zéro : calculer avec
    ce que l'on sait, sans rien mesurer). Renvoie les plans, dans l'ordre des
    variantes, et les stations encore en lice.

    Mesurer sur la route le détour de chacune des centaines de stations du
    trajet prendrait plusieurs minutes. On procède donc par étapes : calcul des
    plans avec des détours estimés ; mesure exacte des détours des seules
    stations retenues ; nouveau calcul si une mesure a changé la donne. On
    s'arrête quand les plans ne retiennent plus que des stations au détour
    mesuré.

    Comme l'estimation est optimiste (la route n'est jamais plus courte que le
    vol d'oiseau), une station écartée sur estimation l'aurait été a fortiori
    sur mesure : chaque plan est le même que si tout avait été mesuré, aux
    sinuosités près.
    """
    actifs = list(candidats)
    for tour in range(tours + 1):
        plans = []
        for cout_arret, valeur_temps_h in variantes:
            plans.append(optimisation.optimiser(
                [_vers_station(c, conso, valeur_temps_h) for c in actifs],
                consommation_totale=conso.total_litres,
                niveau_depart=vehicule["niveau_depart_l"],
                reservoir=vehicule["reservoir_l"],
                reserve=vehicule["reserve_l"],
                valeur_fin=valeur_fin,
                cout_arret=cout_arret,
            ))
        retenues = [a.station.infos for p in plans for a in p.arrets]
        if tour == tours or not mesureur.mesurer(retenues):
            return plans, actifs
        actifs = [c for c in actifs if c["detour_km"] <= detour_max_km]
    return plans, actifs  # jamais atteint : le dernier tour renvoie


def _essayer_mesure(itineraires, candidat):
    try:
        km, minutes, bornes = _mesurer_detour(itineraires, candidat)
        return round(km, 2), round(minutes, 1), bornes
    except itineraire.ServiceIndisponible:
        return None


def _habitude(stations, conso, vehicule, valeur_fin, cout_arret, plein_au_depart):
    """Chiffre une façon de faire habituelle, pour comparaison.

    On ne s'écarte pas de la route, on remplit le réservoir à chaque arrêt, et
    l'on s'arrête quand la jauge passe sous le quart — ou plus tôt si la
    station suivante serait hors de portée. Pas d'arrêt, en revanche, quand on
    peut finir le trajet sans entamer la réserve : personne ne fait le plein
    à dix kilomètres de chez lui, à une station chère, au seul motif que la
    jauge est basse. Avec « plein_au_depart », on
    commence par faire le plein à la station la moins chère des cinq premiers
    kilomètres, comme on le ferait chez soi avant de prendre la route — sauf
    si le réservoir est déjà (presque) plein.
    """
    sur_la_route = sorted(
        (s for s in stations if s.infos["detour_km"] <= DETOUR_HABITUDE_KM),
        key=lambda s: s.consomme_avant,
    )
    reservoir, reserve = vehicule["reservoir_l"], vehicule["reserve_l"]
    choix = []
    niveau = vehicule["niveau_depart_l"]
    consomme = 0.0
    if plein_au_depart:
        # Chez soi, on va à sa station habituelle même un peu à l'écart : le
        # détour toléré est ici celui du calcul, et non celui de la route.
        proches = [s for s in stations if _au_depart(s.infos)]
        if not proches:
            return None
        depart = min(proches, key=lambda s: s.prix)
        a_la_pompe = niveau - depart.consomme_avant - depart.detour_litres / 2
        if reservoir - a_la_pompe >= PLEIN_DEPART_MINI_L:
            choix.append((depart, reservoir))
            niveau = reservoir - depart.detour_litres / 2
            consomme = depart.consomme_avant
            sur_la_route = [s for s in sur_la_route if s.consomme_avant > depart.consomme_avant]
    for i, s in enumerate(sur_la_route):
        niveau -= s.consomme_avant - consomme
        consomme = s.consomme_avant
        suivant = (sur_la_route[i + 1].consomme_avant if i + 1 < len(sur_la_route)
                   else conso.total_litres)
        hors_de_portee = niveau - (suivant - consomme) < reserve
        peut_finir = niveau - (conso.total_litres - consomme) >= reserve
        if (niveau <= SEUIL_HABITUDE * reservoir and not peut_finir) or hors_de_portee:
            choix.append((s, reservoir))
            niveau = reservoir - s.detour_litres / 2
    return optimisation.simuler(choix, conso.total_litres, vehicule["niveau_depart_l"],
                                reservoir, valeur_fin, cout_arret)


def _decrire_arret(arret):
    c = arret.station.infos
    return {
        "id": c["id"],
        "enseigne": c.get("enseigne") or "Station",
        "ville": c.get("ville") or "",
        "adresse": c.get("adresse") or "",
        "lat": c["latitude"], "lon": c["longitude"],
        "km": round(c["km"], 1),
        "km_sens": round(c["km_sens"], 1),
        "sens": "retour" if c["sens"] == 1 else "aller",
        "prix": c["prix"],
        "litres": arret.litres,
        "cout": round(arret.cout, 2),
        "plein": arret.plein,
        "niveau_arrivee": arret.niveau_arrivee,
        "niveau_depart": arret.niveau_depart,
        "detour_km": round(c["detour_km"], 1),
        "detour_min": c.get("detour_min"),
        # Les minutes que compte l'option pour cet arrêt (estimées si le
        # détour n'a pu être mesuré), arrondies comme sur la page.
        "detour_min_compte": _arrondi(_minutes_detour(c)),
        "detour_mesure": _detour_mesure(c),
        # Où mesurer le chemin de la station, quand on le demande (page).
        "acces": c.get("acces"),
        "autoroute": bool(c["sur_autoroute"]),
        "maj": c.get("maj"),
    }


def _detour_mesure(candidat):
    """Le détour a-t-il été mesuré sur la route (et non estimé à vol d'oiseau) ?"""
    return bool(candidat["detour_exact"]) and not candidat.get("detour_estime")


def _reference(actifs, conso, vehicule, valeur_fin, cout_arret, valeur_temps_h,
               detour_max_km, mesureur):
    """Votre habitude, chiffrée : elle sert de point de comparaison.

    La première des HABITUDES qui a un sens pour ce trajet et qui respecte la
    réserve, comme le plan doit le faire : une habitude qui finirait sur la
    réserve paraîtrait moins chère pour une mauvaise raison. Les détours de
    ses stations sont mesurés eux aussi, puis l'habitude est chiffrée de
    nouveau avec les mesures. Renvoie (nom, explication, plan) ou None, et
    les stations encore en lice.
    """
    for nom, explication, plein in HABITUDES:
        def chiffrer():
            stations = [_vers_station(c, conso, valeur_temps_h) for c in actifs]
            return _habitude(stations, conso, vehicule, valeur_fin, cout_arret, plein)
        habitude = chiffrer()
        if habitude is None:
            continue
        if mesureur.mesurer([a.station.infos for a in habitude.arrets]):
            actifs = [c for c in actifs if c["detour_km"] <= detour_max_km]
            habitude = chiffrer()
        if habitude is None or not _respecte_la_reserve(habitude, vehicule):
            continue
        return (nom, explication, habitude), actifs
    return None, actifs


def _manques_de_reserve(plan, vehicule):
    """Où le plan passe-t-il sous la réserve, et de combien ?

    Renvoie la liste des (rang, litres) : le rang de l'arrêt où l'on arrive
    sous la réserve — ou le nombre d'arrêts, pour l'arrivée — et ce qu'il
    manque. Comme dans le calcul optimal, qui part déjà sous la réserve peut
    rouler sur ce qui reste jusqu'au premier arrêt. Tolérance d'un
    demi-décilitre, pour les arrondis au dixième de litre.
    """
    reserve = vehicule["reserve_l"]
    depart_sous_la_reserve = vehicule["niveau_depart_l"] < reserve
    manques = [(i, reserve - a.niveau_arrivee) for i, a in enumerate(plan.arrets)
               if a.niveau_arrivee < reserve - 0.05 and not (i == 0 and depart_sous_la_reserve)]
    if plan.niveau_final < reserve - 0.05:
        manques.append((len(plan.arrets), reserve - plan.niveau_final))
    return manques


def _respecte_la_reserve(plan, vehicule):
    """Le plan garde-t-il la réserve à chaque pompe et à l'arrivée ?"""
    return not _manques_de_reserve(plan, vehicule)


def _rejouer(plan, conso, vehicule, valeur_fin, cout_arret):
    """Le plan optimal, recompté au litre près, comme les habitudes.

    Le calcul optimal travaille au dixième de litre : positions et détours y
    sont arrondis. Les habitudes, elles, sont comptées au litre exact par
    optimisation.simuler. Comparer les deux ferait apparaître des écarts de
    quelques centimes entre deux façons de faire identiques. On recompte donc
    chaque plan de la même façon : mêmes arrêts, même quantité (« le plein »
    restant le plein).

    Au litre exact, un plan juste au dixième peut passer un ou deux décilitres
    sous la réserve. On complète alors de ce qui manque l'arrêt qui précède.
    Si c'est un plein, il n'y a rien à faire — un arrêt plus ancien n'y
    changerait rien, puisque le plein remet le réservoir à ras — et ce
    décilitre, qui ne vient que des arrondis, reste. Si le recomptage change
    le plan (un arrêt qui ne servirait plus à rien), on garde le plan tel quel.
    """
    reservoir = vehicule["reservoir_l"]
    stations = [a.station for a in plan.arrets]
    quantites = [reservoir if a.plein else a.litres for a in plan.arrets]
    for _ in range(len(stations) + 3):
        rejoue = optimisation.simuler(list(zip(stations, quantites)), conso.total_litres,
                                      vehicule["niveau_depart_l"], reservoir, valeur_fin,
                                      cout_arret)
        if rejoue is None or len(rejoue.arrets) != len(plan.arrets):
            return plan
        for rang, manque in _manques_de_reserve(rejoue, vehicule):
            k = rang - 1
            if k >= 0 and not rejoue.arrets[k].plein:
                quantites[k] = round(quantites[k] + math.ceil(manque * 10 - 1e-6) / 10, 1)
                break
        else:
            return rejoue
    return rejoue


@dataclass(eq=False)
class _Option:
    """Un plan, et ce qu'il coûte en argent et en temps."""
    plan: optimisation.Plan
    nb_arrets: int
    # Détour, tous arrêts confondus : la somme de ce qu'affiche chaque arrêt
    # (kilomètres au dixième, minutes à l'unité), pour que la carte et le
    # tableau des arrêts disent la même chose.
    detour_km: float
    detour_min: float
    detour_estime: bool    # une partie du détour n'a pu être mesurée
    # Le carburant brûlé, en euros : ce qu'on paie, moins ce que l'on gagne
    # (ou plus ce que l'on perd) de carburant dans le réservoir entre le départ
    # et l'arrivée, compté au prix où l'on referait le plein sur place.
    cout_carburant: float
    # Le même, plus le temps des arrêts et des détours (minutes affichées)
    # compté selon les réglages : le plan conseillé est celui qui le rend le
    # plus petit possible.
    cout_avec_temps: float
    # Minutes de détour exactes : pour départager deux options qui affichent
    # le même temps.
    minutes_exactes: float = None


def _chiffrer(plan, niveau_depart, valeur_fin, cout_arret, valeur_temps_h):
    km = exactes = 0.0
    minutes = 0
    estime = False
    for a in plan.arrets:
        c = a.station.infos
        km += round(c["detour_km"], 1)
        exactes += _minutes_detour(c)
        minutes += _arrondi(_minutes_detour(c))
        if c["detour_km"] >= 0.05 and not _detour_mesure(c):
            estime = True
    # Le restant est valorisé au litre près (« valeur_restant ») : le niveau
    # final affiché, arrondi au dixième, fausserait la comparaison.
    carburant = plan.depense - plan.valeur_restant + niveau_depart * valeur_fin
    temps = len(plan.arrets) * cout_arret + minutes * valeur_temps_h / 60
    return _Option(plan, len(plan.arrets), round(km, 1), minutes, estime,
                   round(carburant, 2), round(carburant + temps, 2), round(exactes, 2))


def _signature(option, decimales=0):
    """Les arrêts de l'option : stations et quantités, à l'unité par défaut."""
    return tuple((a.station.infos["id"], a.station.infos["sens"], round(a.litres, decimales))
                 for a in option.plan.arrets)


def _arrondi(valeur):
    """Arrondi à l'unité, la moitié vers le haut, comme sur la page."""
    return int(math.floor(valeur + 0.5))


def _duree(option):
    """Le temps que l'option fait perdre, en minutes : le détour, tel que la
    page l'affiche, plus MINUTES_PAR_ARRET par arrêt. Deux options qui
    affichent les mêmes arrêts et les mêmes minutes prennent donc le même
    temps."""
    return _arrondi(option.detour_min) + MINUTES_PAR_ARRET * option.nb_arrets


def _temps_precis(option):
    """Le temps perdu, départagé par les minutes exactes : à temps affiché
    égal, la plus rapide est celle dont le détour est vraiment le plus court."""
    exactes = option.detour_min if option.minutes_exactes is None else option.minutes_exactes
    return _duree(option), exactes


def _plus_rapide(y, x):
    """y fait-elle perdre moins de temps que x ?"""
    return _duree(y) < _duree(x)


def _domine(y, x):
    """L'option y rend-elle l'option x inutile ?

    Oui si y ne prend pas plus de temps et, quand elle en prend moins, si x ne
    rapporte pas au moins ECONOMIE_MINIMALE de plus. À temps égal, il suffit
    que y ne coûte pas plus.
    """
    if _duree(y) > _duree(x):
        return False
    if _plus_rapide(y, x):
        return y.cout_carburant <= x.cout_carburant + ECONOMIE_MINIMALE
    return y.cout_carburant <= x.cout_carburant


def _choisir_options(options, conseillee, reference=None):
    """Les options qui valent la peine, de la plus rapide à la plus économique.

    On part du plan conseillé, toujours gardé, puis l'on passe les autres de
    la plus rapide à la plus lente, et à temps égal de la moins chère à la
    plus chère : chacune n'est gardée que si aucune option déjà gardée, ni
    l'habitude, ne la rend inutile (voir « _domine »). Une option écartée n'en
    écarte donc jamais une autre ; et une option gardée ne peut être rendue
    inutile par une option vue après elle, qui prend au moins autant de temps
    et, à temps égal, coûte au moins autant. S'il en reste plus de
    OPTIONS_MAX, on garde le plan conseillé, la plus rapide, la plus
    économique, puis les plus proches du plan conseillé selon les réglages.
    """
    ordre = lambda o: (_duree(o), o.cout_carburant, o.nb_arrets)  # noqa: E731
    gardees = [conseillee]
    juges = [reference] if reference else []
    for x in sorted((o for o in options if o is not conseillee), key=ordre):
        if any(_signature(x) == _signature(g) for g in gardees):
            continue
        if any(_domine(y, x) for y in gardees + juges):
            continue
        gardees.append(x)
    gardees.sort(key=ordre)
    if len(gardees) > OPTIONS_MAX:
        choix = [conseillee, gardees[0], min(gardees, key=lambda o: o.cout_carburant)]
        for o in sorted(gardees, key=lambda o: o.cout_avec_temps):
            if not any(o is c for c in choix):
                choix.append(o)
        retenues = []
        for o in choix:
            if not any(o is r for r in retenues) and len(retenues) < OPTIONS_MAX:
                retenues.append(o)
        gardees = sorted(retenues, key=ordre)
    return gardees


def _economie(option, base):
    """Ce que l'option fait gagner sur « base » (négatif si elle coûte plus)."""
    return round(base.cout_carburant - option.cout_carburant, 2)


def _etiquettes(option, gardees, conseillee, reference):
    """Ce que l'option a de remarquable : conseillée, la plus rapide, la plus économique.

    « La plus rapide » est celle qui fait perdre le moins de temps, à temps
    affiché égal celle dont le détour est vraiment le plus court ; elle doit
    aussi ne pas prendre plus de temps que l'habitude. « La plus économique »
    doit coûter au moins SEUIL_MEME_PRIX de moins que l'habitude, ou, sans
    habitude, que le plan conseillé — le même seuil que l'économie affichée.
    """
    etiquettes = ["conseillee"] if option is conseillee else []
    if len(gardees) > 1:
        base = reference or conseillee
        aussi_rapide = reference is None or _temps_precis(option) <= _temps_precis(reference)
        moins_chere = option is base or _economie(option, base) >= SEUIL_MEME_PRIX
        rapide = min(gardees, key=lambda o: (*_temps_precis(o), o.cout_carburant))
        if option is rapide and aussi_rapide:
            etiquettes.append("rapide")
        if option is min(gardees, key=lambda o: o.cout_carburant) and moins_chere:
            etiquettes.append("economique")
    return etiquettes


def _decrire_plan(plan, niveau_depart, valeur_fin):
    """Le plan pour la page, avec son coût exprimé de façon parlante.

    « cout_net » est ce que le calcul minimise : payé + arrêts − valeur du
    restant. Il devient négatif dès qu'on rapporte plus de carburant qu'on
    n'en avait au départ, ce qui est juste mais déroutant. On y ajoute donc la
    valeur du carburant présent au départ, compté au même prix : on obtient le
    coût du carburant réellement brûlé, plus le temps des arrêts — un nombre
    positif, que tout le monde comprend. Ajouter la même constante à chaque
    plan ne change aucun écart entre eux.
    """
    return {
        "arrets": [_decrire_arret(a) for a in plan.arrets],
        "depense": plan.depense,
        "cout_arrets": plan.cout_arrets,
        "niveau_final": plan.niveau_final,
        "valeur_restant": plan.valeur_restant,
        "cout_net": plan.cout_net,
        "cout_trajet": round(plan.cout_net + niveau_depart * valeur_fin, 2),
    }


def _profil(plan, conso, niveau_depart):
    """Niveau du réservoir le long du trajet, pour la courbe en dents de scie."""
    reperes = sorted(set(np.linspace(0, conso.total_km, 160).round(2).tolist()))
    arrets = sorted(plan.arrets, key=lambda a: a.station.infos["km"])
    points, ajout, j = [], 0.0, 0
    for km in reperes:
        while j < len(arrets) and arrets[j].station.infos["km"] <= km:
            a = arrets[j]
            km_arret = a.station.infos["km"]
            avant = niveau_depart - conso.a(km_arret) + ajout
            points.append({"km": round(km_arret, 1), "niveau": round(avant, 1)})
            ajout += a.litres_servis - a.station.detour_litres
            points.append({"km": round(km_arret, 1),
                           "niveau": round(niveau_depart - conso.a(km_arret) + ajout, 1)})
            j += 1
        points.append({"km": round(km, 1), "niveau": round(niveau_depart - conso.a(km) + ajout, 1)})
    while j < len(arrets):  # arrêt pile à l'arrivée
        a = arrets[j]
        ajout += a.litres_servis - a.station.detour_litres
        j += 1
    return points


def _nombre(valeur, decimales):
    """Un nombre à la française : virgule décimale."""
    return f"{valeur:.{decimales}f}".replace(".", ",")


def _km_affiche(km):
    """Le kilomètre tel que la page l'affiche : arrondi au dixième (comme dans
    la réponse), puis à l'unité, la moitié vers le haut. La phrase et les
    tableaux donnent ainsi le même nombre."""
    return int(math.floor(round(km, 1) + 0.5))


def _litres_texte(litres):
    """Une quantité comme sur la page : au dixième sous dix litres, à l'unité au-delà."""
    return _nombre(litres, 1) if litres < 10 else str(_arrondi(litres))


def _au_depart(candidat):
    """La station est-elle « au départ » : dans les cinq premiers kilomètres
    de l'aller, au dixième près comme sur la page ?"""
    return candidat["sens"] == 0 and round(candidat["km"], 1) <= 5.0


def _ou(station):
    c = station.infos
    return f"{c.get('enseigne') or 'la station'} de {c.get('ville') or '?'}"


def _conseil(plan, valeur_fin, aller_retour=False, economie=None, nom_reference=None,
             conseille=True, plus_rapide=False, identique=False):
    """La réponse en une phrase, avant les détails.

    economie : ce que le plan fait gagner sur l'habitude nommée
    « nom_reference » — ou, sans habitude (nom_reference vide), sur le plan
    conseillé ; négatif s'il coûte plus. plus_rapide : le plan prend-il moins
    de temps ? identique : le plan est-il l'habitude elle-même ?
    """
    return _phrase_arrets(plan, valeur_fin, aller_retour, conseille) + _phrase_economie(
        economie, nom_reference, plus_rapide, identique)


def _phrase_economie(economie, nom_reference, plus_rapide=False, identique=False):
    if economie is None:
        return ""
    if nom_reference:
        habitude = f"votre habitude ({nom_reference.lower()})"
        if identique:
            return f" C'est exactement {habitude}."
        a_qui, que_qui = f"à {habitude}", f"que {habitude}"
    else:
        a_qui, que_qui = "au plan conseillé", "que le plan conseillé"
    if economie >= SEUIL_MEME_PRIX:
        return f" Vous économisez {_nombre(economie, 2)} € par rapport {a_qui}."
    if economie <= -SEUIL_MEME_PRIX:
        return (f" C'est {_nombre(-economie, 2)} € de plus {que_qui}"
                + (", pour gagner du temps." if plus_rapide else "."))
    return f" Cela revient au même prix {que_qui}."


def _phrase_arrets(plan, valeur_fin, aller_retour, conseille):
    arrets = plan.arrets
    if not arrets:
        if not conseille:
            return "Aucun arrêt : vous avez de quoi faire le trajet."
        return ("Aucun arrêt nécessaire : vous avez de quoi faire le trajet, et aucune station "
                f"du chemin ne fait mieux que les {_nombre(valeur_fin, 3)} € du point d'arrivée, "
                "une fois compté le temps de l'arrêt.")
    morceaux = []
    premier = arrets[0]
    if _au_depart(premier.station.infos):
        quantite = "le plein" if premier.plein else f"{_litres_texte(premier.litres)} L"
        morceaux.append(f"Mettez {quantite} avant de partir, chez {_ou(premier.station)} "
                        f"({_nombre(premier.station.prix, 3)} €)")
        suite = arrets[1:]
    else:
        morceaux.append("Inutile de passer à la pompe avant de partir")
        suite = arrets
    for a in suite:
        c = a.station.infos
        ou = f"au km {_km_affiche(c['km_sens'])}"
        if aller_retour:
            ou += " du retour" if c["sens"] == 1 else " de l'aller"
        quantite = "faites le plein" if a.plein else f"mettez {_litres_texte(a.litres)} L"
        morceaux.append(f"{ou}, {quantite} chez {_ou(a.station)} ({_nombre(c['prix'], 3)} €)")
    return " ; ".join(morceaux) + "."


def planifier(depart, arrivee, carburant, vehicule, aller_retour=False,
              km_sur_place=0.0, valeur_fin=None, cout_arret=2.0, valeur_temps_h=15.0,
              detour_max_km=5.0, eviter_autoroutes=False, prix_direct=True):
    """Calcule le plan de ravitaillement d'un trajet.

    depart et arrivee : dictionnaires avec « lat », « lon » et « nom ».
    vehicule : reservoir_l, reserve_l, conso_route, conso_voie_rapide,
    niveau_depart_l.
    """
    _verifier(vehicule)
    if carburant not in config.CARBURANTS:
        raise ParametresInvalides(f"Carburant inconnu : {carburant}")
    if not 0 <= km_sur_place <= 2000:
        raise ParametresInvalides("Les kilomètres sur place doivent être compris entre 0 et 2 000.")
    if not 0.5 <= detour_max_km <= 30:
        raise ParametresInvalides("Le détour accepté doit être compris entre 0,5 et 30 km.")
    if not 0 <= cout_arret <= 50:
        raise ParametresInvalides("Le coût d'un arrêt doit être compris entre 0 et 50 €.")
    if not 0 <= valeur_temps_h <= 200:
        raise ParametresInvalides("La valeur du temps doit être comprise entre 0 et 200 € de l'heure.")

    a = (float(depart["lat"]), float(depart["lon"]))
    b = (float(arrivee["lat"]), float(arrivee["lon"]))
    itineraires = [itineraire.calculer(a, b, eviter_autoroutes)]
    if aller_retour:
        itineraires.append(itineraire.calculer(b, a, eviter_autoroutes))
    conso = Consommation(itineraires, vehicule["conso_route"], vehicule["conso_voie_rapide"],
                         km_sur_place if aller_retour else 0.0)

    avertissements = []
    stations_zone, date_releve = _stations_de_la_zone(itineraires, carburant, detour_max_km)
    candidats = _candidats(itineraires, stations_zone, detour_max_km, conso)
    # Les adresses des stations, en un seul appel au service d'adresses, fait
    # pendant qu'on demande les prix : la mesure des détours s'en servira
    # (voir acces.point_de_la_station).
    adresses = ThreadPoolExecutor(max_workers=1)
    adresses.submit(acces.localiser_stations,
                    [((c["latitude"], c["longitude"]), _adresse(c)) for c in candidats])

    source_prix = f"relevé du {date_releve}" if date_releve else "aucun relevé"
    if prix_direct and candidats:
        try:
            direct = prix_en_direct({c["id"] for c in candidats}, carburant)
            limite = (dt.datetime.now(dt.timezone.utc)
                      - dt.timedelta(days=JOURS_PRIX_PERIME)).isoformat()
            retenus = []
            for c in candidats:
                info = direct.get(str(c["id"]))
                if info is None:
                    retenus.append(c)
                    continue
                if info["indisponible"] or not info["prix"]:
                    continue
                if info["maj"] and info["maj"] < limite:
                    continue
                c["prix"], c["maj"] = float(info["prix"]), info["maj"]
                retenus.append(c)
            candidats = retenus
            source_prix = "en direct"
        except (httpx.HTTPError, ValueError, KeyError):
            avertissements.append(
                "Prix en direct indisponibles : ceux du dernier relevé quotidien sont utilisés.")
    candidats = [c for c in candidats
                 if c.get("prix") and config.PRIX_MINI_PLAUSIBLE <= c["prix"] <= config.PRIX_MAXI_PLAUSIBLE]

    point_final = a if aller_retour else b
    if valeur_fin is None:
        valeur_fin, source_valeur = _prix_de_reference(point_final[0], point_final[1],
                                                       carburant, candidats)
    else:
        source_valeur = "valeur saisie"

    if vehicule["niveau_depart_l"] < vehicule["reserve_l"]:
        avertissements.append(
            "Vous partez sous la réserve : le calcul vous laisse rouler sur ce qui reste "
            "jusqu'au premier arrêt, sans tomber à sec.")

    # Les mesures de détour sont comptées (voir _Mesureur) : le plan des
    # réglages passe en premier et il est affiné jusqu'au bout ; puis les
    # autres façons de compter le temps, puis l'habitude. Enfin, tous les
    # plans sont recalculés une dernière fois, sans rien mesurer de plus, avec
    # tous les détours connus : une mesure faite pour l'un peut changer
    # l'autre, et chaque plan doit correspondre aux détours affichés.
    adresses.shutdown(wait=True)
    mesureur = _Mesureur(itineraires, avertissements)
    reglages = (cout_arret, valeur_temps_h)
    variantes = [reglages] + [v for v in VARIANTES_TEMPS if v != reglages]
    _, actifs = _optimiser_en_affinant(candidats, conso, vehicule, valeur_fin, variantes[:1],
                                       detour_max_km, mesureur, tours=DETOURS_MESURES_MAX)
    _, actifs = _optimiser_en_affinant(actifs, conso, vehicule, valeur_fin, variantes[1:],
                                       detour_max_km, mesureur, tours=TOURS_AFFINAGE)
    habitude, actifs = _reference(actifs, conso, vehicule, valeur_fin, cout_arret,
                                  valeur_temps_h, detour_max_km, mesureur)
    plans, actifs = _optimiser_en_affinant(actifs, conso, vehicule, valeur_fin, variantes,
                                           detour_max_km, mesureur, tours=0)
    plans = [_rejouer(p, conso, vehicule, valeur_fin, cout_arret) for p in plans]

    niveau_depart = vehicule["niveau_depart_l"]
    chiffrer = lambda p: _chiffrer(p, niveau_depart, valeur_fin, *reglages)  # noqa: E731
    reference = chiffrer(habitude[2]) if habitude else None
    nom_reference = habitude[0] if habitude else None
    # Le plan conseillé : celui qui coûte le moins selon les réglages, argent
    # et temps confondus, une fois tous les plans recomptés au litre près.
    # L'habitude est du nombre : le calcul optimal travaille au dixième de
    # litre, et ses arrondis peuvent lui faire préférer, pour un centime
    # gagné sur le papier, un plan qui coûte en vérité un peu plus. À coût
    # égal, le moins d'arrêts, puis le moins de détour.
    en_lice = [chiffrer(p) for p in plans] + ([replace(reference)] if reference else [])
    conseillee = min(en_lice, key=lambda o: (o.cout_avec_temps, o.nb_arrets, o.detour_min))
    plan = conseillee.plan
    gardees = _choisir_options(en_lice, conseillee, reference)
    # Les économies se comptent sur l'habitude ; sans habitude, sur le plan
    # conseillé.
    base = reference or conseillee

    def decrire(o, etiquettes):
        economie = _economie(o, base) if o is not base else None
        identique = (reference is not None and o is not reference
                     and _signature(o, 1) == _signature(reference, 1))
        return {
            **_decrire_plan(o.plan, niveau_depart, valeur_fin),
            # Le temps compté selon les réglages, quelle que soit la variante
            # qui a trouvé le plan.
            "cout_arrets": round(o.cout_avec_temps - o.cout_carburant, 2),
            "cout_net": round(o.cout_avec_temps - niveau_depart * valeur_fin, 2),
            "cout_trajet": o.cout_avec_temps,
            "nb_arrets": o.nb_arrets,
            "detour_km": o.detour_km,
            "detour_min": o.detour_min,
            "detour_estime": o.detour_estime,
            "duree_min": _duree(o),
            "cout_carburant": o.cout_carburant,
            "cout_avec_temps": o.cout_avec_temps,
            "economie": economie,
            "etiquettes": etiquettes,
            "conseil": _conseil(o.plan, valeur_fin, aller_retour, economie, nom_reference,
                                conseille=o is conseillee,
                                plus_rapide=_plus_rapide(o, base), identique=identique),
            "profil": _profil(o.plan, conso, niveau_depart),
        }

    # Le plan conseillé d'abord ; les autres options ensuite, de la plus
    # rapide à la plus économique.
    options = [decrire(o, _etiquettes(o, gardees, conseillee, reference))
               for o in [conseillee] + [o for o in gardees if o is not conseillee]]
    description_reference = None
    if habitude:
        description_reference = {**decrire(reference, ["habitude"]),
                                  "nom": habitude[0], "explication": habitude[1]}
    conseil = next(o["conseil"] for o in options if "conseillee" in o["etiquettes"])

    retenues = {a.station.infos["id"] for a in plan.arrets}
    vues = {}
    for c in actifs:
        cle = (c["id"], c["sens"])
        vues[cle] = {
            "id": c["id"], "enseigne": c.get("enseigne") or "Station", "ville": c.get("ville") or "",
            "lat": c["latitude"], "lon": c["longitude"], "prix": c["prix"],
            "km": round(c["km"], 1), "km_sens": round(c["km_sens"], 1),
            "sens": "retour" if c["sens"] == 1 else "aller",
            "detour_km": round(c["detour_km"], 1), "detour_mesure": _detour_mesure(c),
            "autoroute": bool(c["sur_autoroute"]), "retenue": c["id"] in retenues,
        }

    return {
        "trajet": {
            "depart": depart, "arrivee": arrivee, "aller_retour": aller_retour,
            "carburant": carburant,
            "distance_km": round(conso.total_km, 1),
            "duree_min": round(sum(i.duree_min for i in itineraires)),
            "km_voie_rapide": round(sum(i.km_sur_voie_rapide() for i in itineraires), 1),
            "km_sur_place": km_sur_place if aller_retour else 0,
            "consommation_l": round(conso.total_litres, 1),
            "traces": [i.simplifie() for i in itineraires],
        },
        "vehicule": vehicule,
        "reglages": {"cout_arret": cout_arret, "valeur_temps_h": valeur_temps_h,
                     "detour_max_km": detour_max_km, "eviter_autoroutes": eviter_autoroutes},
        "valeur_fin": valeur_fin, "valeur_fin_source": source_valeur,
        "prix_source": source_prix,
        "plan": {cle: options[0][cle] for cle in _decrire_plan(plan, niveau_depart, valeur_fin)},
        "options": options,
        "reference": description_reference,
        "economies_sur": "habitude" if reference else "conseillee",
        "conseil": conseil,
        "profil": _profil(plan, conso, niveau_depart),
        "stations": sorted(vues.values(), key=lambda s: s["km"]),
        "avertissements": avertissements,
    }
