"""Préparer un trajet : itinéraire, stations du chemin, plan de ravitaillement.

C'est ici que les pièces s'assemblent :

1. l'itinéraire (aller, et retour s'il y a lieu) est demandé à l'IGN ;
2. les stations proches du tracé sont tirées de la base, puis leurs prix
   rafraîchis en direct auprès du flux officiel — un prix de la veille peut
   avoir bougé, et une station peut être en rupture ;
3. la consommation est calculée tronçon par tronçon, selon la vitesse ;
4. le plan optimal est calculé, en mesurant sur la route le détour exact de
   chaque station qu'il envisage de retenir (voir « _affiner ») ;
5. deux façons de faire habituelles sont chiffrées avec la même comptabilité,
   pour dire ce que le plan fait gagner.
"""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import math
import statistics

import httpx
import numpy as np

from carburants import base, config
from carburants.trajet import couloir, itineraire, optimisation

# Stations dont le prix n'a pas été mis à jour depuis plus longtemps que cela :
# probablement fermées ou abandonnées. Une station en activité change son prix
# plusieurs fois par mois.
JOURS_PRIX_PERIME = 30

# Rayon autour du point d'arrivée pour estimer le prix « habituel » sur place,
# qui donne sa valeur au carburant restant dans le réservoir.
RAYON_PRIX_ARRIVEE_KM = 10

# Nombre maximal de tours d'affinage des détours, et de détours mesurés.
TOURS_AFFINAGE = 8
DETOURS_MESURES_MAX = 40

# Les façons de faire habituelles se ravitaillent quand la jauge descend sous
# le quart du réservoir, sans détour notable.
SEUIL_HABITUDE = 0.25
DETOUR_HABITUDE_KM = 1.0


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
            """SELECT s.id, s.adresse, s.ville, s.enseigne, s.latitude, s.longitude,
                      s.sur_autoroute, p.prix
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
            candidats.append({
                **s,
                "sens": sens,
                "km_sens": proj.position_km,
                "km": conso.departs_km[sens] + proj.position_km,
                "ecart_km": proj.ecart_km,
                "voie_rapide": bool(it.rapide[proj.troncon] or it.autoroute[proj.troncon]),
                "detour_km": detour_km,
                "detour_min": None,
                "detour_exact": exact,
            })
    return candidats


def _mesurer_detour(itineraires, candidat):
    """Détour réel d'une station, mesuré sur la route.

    On prend deux points du trajet encadrant la station, puis on compare le
    trajet qui passe par la station au trajet direct entre ces deux points.
    Sur voie rapide, l'écart pris est large : pour rejoindre une station
    proche à vol d'oiseau, il faut souvent sortir à l'échangeur précédent et
    reprendre l'autoroute au suivant.
    """
    it = itineraires[candidat["sens"]]
    fenetre = 20.0 if candidat["voie_rapide"] else 3.0 + 2 * candidat["ecart_km"]
    avant = it.point_a(candidat["km_sens"] - fenetre)
    apres = it.point_a(candidat["km_sens"] + fenetre)
    station = (candidat["latitude"], candidat["longitude"])
    via_km, via_min = itineraire.distance_via(avant, station, apres)
    direct_km, direct_min = itineraire.distance_directe(avant, apres)
    return max(0.0, via_km - direct_km), max(0.0, via_min - direct_min)


# Vitesse supposée sur un détour dont on n'a pas encore mesuré la durée. Elle
# est volontairement haute : la durée estimée reste ainsi en deçà de la vraie,
# ce qui préserve le raisonnement de « _optimiser_en_affinant ».
VITESSE_DETOUR_ESTIME = 60.0


def _vers_station(candidat, conso, valeur_temps_h):
    minutes = candidat.get("detour_min")
    if minutes is None:
        minutes = candidat["detour_km"] / VITESSE_DETOUR_ESTIME * 60
    return optimisation.Station(
        consomme_avant=conso.a(candidat["km"]),
        prix=candidat["prix"],
        detour_litres=candidat["detour_km"] * conso.conso_route / 100,
        infos=candidat,
        cout_fixe=minutes * valeur_temps_h / 60,
    )


def _optimiser_en_affinant(itineraires, candidats, conso, vehicule, valeur_fin,
                           cout_arret, valeur_temps_h, detour_max_km, avertissements):
    """Calcule le plan en mesurant les détours au fur et à mesure.

    Mesurer sur la route le détour de chacune des centaines de stations du
    trajet prendrait plusieurs minutes. On procède donc par étapes : calcul du
    plan avec des détours estimés ; mesure exacte des détours des seules
    stations retenues ; nouveau calcul si une mesure a changé la donne. On
    s'arrête quand le plan ne retient plus que des stations au détour mesuré.

    Comme l'estimation est optimiste (la route n'est jamais plus courte que le
    vol d'oiseau), une station écartée sur estimation l'aurait été a fortiori
    sur mesure : le plan final est le même que si tout avait été mesuré, aux
    sinuosités près.
    """
    mesures = 0
    actifs = list(candidats)
    for _ in range(TOURS_AFFINAGE):
        plan = optimisation.optimiser(
            [_vers_station(c, conso, valeur_temps_h) for c in actifs],
            consommation_totale=conso.total_litres,
            niveau_depart=vehicule["niveau_depart_l"],
            reservoir=vehicule["reservoir_l"],
            reserve=vehicule["reserve_l"],
            valeur_fin=valeur_fin,
            cout_arret=cout_arret,
        )
        a_mesurer = [a.station.infos for a in plan.arrets if not a.station.infos["detour_exact"]]
        if not a_mesurer or mesures >= DETOURS_MESURES_MAX:
            return plan, actifs
        with ThreadPoolExecutor(max_workers=4) as executeur:
            resultats = list(executeur.map(
                lambda c: _essayer_mesure(itineraires, c), a_mesurer))
        mesures += len(a_mesurer)
        for candidat, resultat in zip(a_mesurer, resultats):
            candidat["detour_exact"] = True
            if resultat is None:
                candidat["detour_estime"] = True
                if "détour" not in " ".join(avertissements):
                    avertissements.append(
                        "Certains détours n'ont pu être mesurés sur la route : ils sont estimés.")
                continue
            candidat["detour_km"], candidat["detour_min"] = resultat
        actifs = [c for c in actifs if c["detour_km"] <= detour_max_km]
    return plan, actifs


def _essayer_mesure(itineraires, candidat):
    try:
        km, minutes = _mesurer_detour(itineraires, candidat)
        return round(km, 2), round(minutes, 1)
    except itineraire.ServiceIndisponible:
        return None


def _habitude(stations, conso, vehicule, valeur_fin, cout_arret, plein_au_depart):
    """Chiffre une façon de faire habituelle, pour comparaison.

    On ne s'écarte pas de la route, on remplit le réservoir à chaque arrêt, et
    l'on s'arrête quand la jauge passe sous le quart — ou plus tôt si la
    station suivante serait hors de portée. Avec « plein_au_depart », on
    commence par faire le plein à la station la moins chère des cinq premiers
    kilomètres, comme on le ferait chez soi avant de prendre la route.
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
        proches = [s for s in stations if s.infos["km"] <= 5.0 and s.infos["sens"] == 0]
        if not proches:
            return None
        depart = min(proches, key=lambda s: s.prix)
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
        if niveau <= SEUIL_HABITUDE * reservoir or hors_de_portee:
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
        "autoroute": bool(c["sur_autoroute"]),
        "maj": c.get("maj"),
    }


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
            ajout += a.litres - a.station.detour_litres
            points.append({"km": round(km_arret, 1),
                           "niveau": round(niveau_depart - conso.a(km_arret) + ajout, 1)})
            j += 1
        points.append({"km": round(km, 1), "niveau": round(niveau_depart - conso.a(km) + ajout, 1)})
    while j < len(arrets):  # arrêt pile à l'arrivée
        a = arrets[j]
        ajout += a.litres - a.station.detour_litres
        j += 1
    return points


def _nombre(valeur, decimales):
    """Un nombre à la française : virgule décimale."""
    return f"{valeur:.{decimales}f}".replace(".", ",")


def _ou(station):
    c = station.infos
    return f"{c.get('enseigne') or 'la station'} de {c.get('ville') or '?'}"


def _conseil(plan, comparaisons, valeur_fin, aller_retour=False):
    """La réponse en une phrase, avant les détails."""
    arrets = plan.arrets
    if not arrets:
        return ("Aucun arrêt nécessaire : vous avez de quoi faire le trajet, et aucune station "
                f"du chemin ne fait mieux que les {_nombre(valeur_fin, 3)} € du point d'arrivée, "
                "une fois compté le temps de l'arrêt.")
    morceaux = []
    premier = arrets[0]
    if premier.station.infos["km"] <= 5:
        quantite = "le plein" if premier.plein else f"{_nombre(premier.litres, 0)} L"
        morceaux.append(f"Mettez {quantite} avant de partir, chez {_ou(premier.station)} "
                        f"({_nombre(premier.station.prix, 3)} €)")
        suite = arrets[1:]
    else:
        morceaux.append("Inutile de passer à la pompe avant de partir")
        suite = arrets
    for a in suite:
        c = a.station.infos
        ou = f"au km {_nombre(c['km_sens'], 0)}"
        if aller_retour:
            ou += " du retour" if c["sens"] == 1 else " de l'aller"
        quantite = "faites le plein" if a.plein else f"mettez {_nombre(a.litres, 0)} L"
        morceaux.append(f"{ou}, {quantite} chez {_ou(a.station)} ({_nombre(c['prix'], 3)} €)")
    phrase = " ; ".join(morceaux) + "."
    gains = [c["gain"] for c in comparaisons if c.get("gain") is not None]
    if gains and max(gains) >= 0.5:
        phrase += (f" Vous y gagnez jusqu'à {_nombre(max(gains), 2)} € par rapport aux "
                   "habitudes chiffrées plus bas.")
    return phrase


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

    plan, actifs = _optimiser_en_affinant(
        itineraires, candidats, conso, vehicule, valeur_fin, cout_arret,
        valeur_temps_h, detour_max_km, avertissements)

    stations_finales = [_vers_station(c, conso, valeur_temps_h) for c in actifs]
    comparaisons = []
    for nom, explication, plein in (
        ("Plein avant de partir",
         "plein à la station la moins chère près du départ, puis plein au besoin sur la route",
         True),
        ("Au fil de la route",
         "plein dans la première station du chemin quand la jauge passe sous le quart",
         False),
    ):
        habitude = _habitude(stations_finales, conso, vehicule, valeur_fin, cout_arret, plein)
        if habitude is None:
            continue
        comparaisons.append({
            "nom": nom, "explication": explication,
            **_decrire_plan(habitude, vehicule["niveau_depart_l"], valeur_fin),
            "gain": round(habitude.cout_net - plan.cout_net, 2),
        })

    retenues = {a.station.infos["id"] for a in plan.arrets}
    vues = {}
    for c in actifs:
        cle = (c["id"], c["sens"])
        vues[cle] = {
            "id": c["id"], "enseigne": c.get("enseigne") or "Station", "ville": c.get("ville") or "",
            "lat": c["latitude"], "lon": c["longitude"], "prix": c["prix"],
            "km": round(c["km"], 1), "km_sens": round(c["km_sens"], 1),
            "sens": "retour" if c["sens"] == 1 else "aller",
            "detour_km": round(c["detour_km"], 1), "detour_mesure": bool(c["detour_exact"]),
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
        "plan": _decrire_plan(plan, vehicule["niveau_depart_l"], valeur_fin),
        "comparaisons": comparaisons,
        "conseil": _conseil(plan, comparaisons, valeur_fin, aller_retour),
        "profil": _profil(plan, conso, vehicule["niveau_depart_l"]),
        "stations": sorted(vues.values(), key=lambda s: s["km"]),
        "avertissements": avertissements,
    }
