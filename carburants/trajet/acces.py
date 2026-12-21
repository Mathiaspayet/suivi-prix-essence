"""Le chemin d'une station : où quitter sa route, comment y aller, où la reprendre.

Pour mesurer le détour qu'impose une station, on demande à l'IGN deux trajets
entre deux points de la route qui l'encadrent (« avant » et « après ») : le
trajet direct, qui suit la route, et le trajet qui passe par la station. Le
détour est la différence des deux, en kilomètres comme en minutes.

Les deux tracés se superposent au début et à la fin : tant qu'ils se
confondent, on roule sur sa route. L'endroit où ils se séparent est la
**sortie** ; celui où ils se rejoignent, le **retour** sur la route. Entre les
deux, les consignes de l'IGN (« tournez à droite sur… ») décrivent le chemin
de la station.

Si les tracés se séparent dès le point « avant », ou ne se rejoignent qu'au
point « après », ces points étaient trop proches de la station : le meilleur
chemin commence peut-être plus tôt, ou finit plus tard. La mesure est alors
refaite sur une portion de route plus longue (voir plan._mesurer_detour).
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import re
from types import SimpleNamespace

import numpy as np

from carburants.trajet import couloir, itineraire

# Un point du trajet par la station est « sur la route » s'il est à moins de
# 25 m du trajet direct. Les deux tracés viennent du même réseau routier : sur
# une portion commune, leurs points coïncident.
SEUIL_SUR_LA_ROUTE_KM = 0.025
# Un recul de quelques mètres le long de la route est un arrondi ; au-delà,
# c'est un demi-tour : on a quitté sa route, même si l'on roule dessus.
RECUL_TOLERE_KM = 0.01
# Une consigne qui commence à moins de 20 m de la sortie ou du retour est
# celle qui y mène.
TOLERANCE_KM = 0.02
POINTS_TRACE_MAX = 300


@dataclass
class Detour:
    km: float               # trajet par la station − trajet direct
    minutes: float
    sortie_km: float        # où l'on quitte sa route, en km depuis « avant »
    retour_km: float        # où on la retrouve, en km depuis « avant »
    commun_avant_km: float  # route commune aux deux tracés avant la sortie
    commun_apres_km: float  # route commune après le retour
    trace: list = field(default_factory=list)      # (lat, lon), de la sortie au retour
    consignes: list = field(default_factory=list)  # {"texte", "km", "role"}
    station: tuple = None                          # où le chemin atteint la station


def _approximatif(point):
    """Coordonnées données au millième de degré près (une centaine de mètres) :
    c'est le cas de plus de la moitié des stations du fichier officiel."""
    return all(abs(x * 1000 - round(x * 1000)) < 1e-6 for x in point)


def point_de_la_station(station, adresse="", accrocher=False):
    """Le point où l'on va chercher la station, pour en calculer le chemin.

    - Coordonnées approximatives (au millième de degré) : on prend la
      position de son adresse, si le service d'adresses de l'IGN la trouve
      au numéro près, à moins de 400 m. Une station de zone commerciale,
      placée au hasard de l'arrondi au bord d'une autre route, se retrouve
      ainsi dans sa rue.
    - Sinon, avec « accrocher » (station au bord d'une voie rapide, hors
      aire) : on la rattache à la route ordinaire la plus proche, car on ne
      la rejoint pas depuis l'autoroute (voir
      itineraire.accrocher_hors_autoroute). Inutile pour une station
      retrouvée à son adresse : elle est déjà dans sa rue.
    """
    point = (float(station[0]), float(station[1]))
    if adresse and _approximatif(point):
        trouve = itineraire.localiser_adresse(adresse, point)
        if trouve:
            return trouve
    if accrocher:
        point = itineraire.accrocher_hors_autoroute(point)
    return point


def localiser_stations(stations):
    """Cherche d'un coup les adresses utiles d'une liste de stations, couples
    (position, adresse) : point_de_la_station les trouvera ensuite sans rien
    redemander."""
    itineraire.localiser_adresses([
        (adresse, (float(point[0]), float(point[1]))) for point, adresse in stations
        if adresse and _approximatif((float(point[0]), float(point[1])))])


def calculer(avant, station, apres, eviter_autoroutes=False, details=True):
    """Le détour d'une station entre deux points de la route, et son chemin.

    « station » est le point où l'on va la chercher (voir point_de_la_station).
    """
    with ThreadPoolExecutor(max_workers=1) as fond:
        # Les deux trajets sont demandés en même temps.
        direct = fond.submit(itineraire.reponse, avant, apres,
                             eviter_autoroutes=eviter_autoroutes)
        via = itineraire.reponse(avant, apres, etapes=[station],
                                 eviter_autoroutes=eviter_autoroutes, details=details)
        return analyser(via, direct.result())


def decrire(detour):
    """Le détour pour la page."""
    return {
        "detour_km": round(detour.km, 2),
        "detour_min": round(detour.minutes, 1),
        "sortie_km": round(detour.sortie_km, 2),
        "retour_km": round(detour.retour_km, 2),
        "trace": [[round(lat, 5), round(lon, 5)] for lat, lon in detour.trace],
        "station": [round(x, 5) for x in detour.station] if detour.station else None,
        "consignes": detour.consignes,
    }


def _points(donnees):
    coordonnees = donnees["geometry"]["coordinates"]
    return np.array([(float(c[1]), float(c[0])) for c in coordonnees], dtype=float)


def _cumul(points, total_km):
    """Distance depuis le premier point, recalée sur la distance de l'IGN."""
    longueurs = itineraire.distance_km(points[:-1, 0], points[:-1, 1], points[1:, 0], points[1:, 1])
    cumul = np.concatenate([[0.0], np.cumsum(longueurs)])
    if cumul[-1] > 0 and total_km > 0:
        cumul *= total_km / cumul[-1]
    return cumul


def analyser(via, direct):
    """Compare le trajet par la station (« via ») au trajet direct.

    Renvoie un Detour. Les consignes ne sont rédigées que si la réponse « via »
    les contient (demande faite avec « details »).
    """
    try:
        via_points, direct_points = _points(via), _points(direct)
        via_km, via_min = float(via["distance"]), float(via["duration"])
        direct_km, direct_min = float(direct["distance"]), float(direct["duration"])
        station_km = float(via["portions"][0]["distance"])
    except (KeyError, TypeError, ValueError, IndexError) as erreur:
        raise itineraire.ServiceIndisponible(f"Réponse d'itinéraire inattendue ({erreur}).")
    if len(via_points) < 2 or len(direct_points) < 2:
        raise itineraire.ServiceIndisponible("Itinéraire vide.")

    via_cumul = _cumul(via_points, via_km)
    route = SimpleNamespace(points=direct_points, cumul_km=_cumul(direct_points, direct_km))
    projections = couloir.projeter(route, via_points[:, 0], via_points[:, 1],
                                   SEUIL_SUR_LA_ROUTE_KM)
    i_station = int(np.argmin(np.abs(via_cumul - station_km)))

    # Du point « avant », on suit sa route tant que les tracés se confondent
    # et qu'on y avance...
    i_sortie, position = 0, -np.inf
    for i in range(i_station + 1):
        p = projections[i]
        if p is None or p.position_km < position - RECUL_TOLERE_KM:
            break
        i_sortie, position = i, max(position, p.position_km)
    # ... et, depuis le point « après », on remonte de même.
    i_retour, position = len(via_points) - 1, np.inf
    for i in range(len(via_points) - 1, i_station - 1, -1):
        p = projections[i]
        if p is None or p.position_km > position + RECUL_TOLERE_KM:
            break
        i_retour, position = i, min(position, p.position_km)

    sortie_km = projections[i_sortie].position_km if projections[i_sortie] else 0.0
    retour_km = projections[i_retour].position_km if projections[i_retour] else direct_km
    trace = via_points[i_sortie:i_retour + 1]
    if len(trace) > POINTS_TRACE_MAX:
        garder = np.unique(np.linspace(0, len(trace) - 1, POINTS_TRACE_MAX).astype(int))
        trace = trace[garder]
    return Detour(
        km=max(0.0, via_km - direct_km),
        minutes=max(0.0, via_min - direct_min),
        sortie_km=sortie_km,
        retour_km=retour_km,
        commun_avant_km=sortie_km,
        commun_apres_km=max(0.0, direct_km - retour_km),
        trace=[(float(lat), float(lon)) for lat, lon in trace],
        consignes=consignes(via, via_km, via_cumul[i_sortie], via_cumul[i_retour]),
        station=(float(via_points[i_station, 0]), float(via_points[i_station, 1])),
    )


# --- Les consignes, en français ----------------------------------------------

DIRECTIONS = {
    "left": "à gauche", "right": "à droite",
    "slight left": "légèrement à gauche", "slight right": "légèrement à droite",
    "sharp left": "franchement à gauche", "sharp right": "franchement à droite",
    "straight": "tout droit", "uturn": "demi-tour",
}

ABREVIATIONS = {
    "ALL": "allée", "AV": "avenue", "BD": "boulevard", "CHE": "chemin", "CHEM": "chemin",
    "CR": "chemin rural", "CRS": "cours", "IMP": "impasse", "LOT": "lotissement",
    "PL": "place", "PTE": "porte", "QU": "quai", "R": "rue", "RES": "résidence",
    "RPT": "rond-point", "RTE": "route", "SQ": "square", "VC": "voie communale",
}
PETITS_MOTS = {"de", "du", "des", "la", "le", "les", "au", "aux", "et", "sur", "en", "a"}


def _mot(mot, premier):
    if premier and mot in ABREVIATIONS:
        return ABREVIATIONS[mot].capitalize()
    if mot in ("ZA", "ZI", "ZAC", "ZAE", "RN", "RD"):
        return mot
    if mot == "ST":
        return "Saint"
    if mot == "STE":
        return "Sainte"
    if "'" in mot:
        article, reste = mot.split("'", 1)
        article = article.lower() if not premier else article.capitalize()
        return f"{article}'{_mot(reste, False)}" if reste else article + "'"
    if not premier and mot.lower() in PETITS_MOTS:
        return mot.lower()
    return "-".join(m.capitalize() for m in mot.lower().split("-"))


def nom_de_voie(nom):
    """Le nom d'une voie, lisible : « RTE D'ESCOURCE » devient « Route d'Escource ».

    Les numéros de route (« D834 », « A 63 ») et les noms déjà écrits en
    minuscules restent tels quels ; de deux noms (« Autoroute des
    Estuaires/Autoroute des Landes »), on garde le premier.
    """
    if not isinstance(nom, str):
        return ""
    nom = nom.split("/")[0].strip()
    if not nom or nom != nom.upper() or re.fullmatch(r"[A-Z]{1,3}\s?\d+[A-Z0-9]*", nom):
        return nom
    return " ".join(_mot(m, i == 0) for i, m in enumerate(nom.split()))


def _ordinal(n):
    return "1re" if n == 1 else f"{n}e"


def texte(etape):
    """La consigne d'une étape de l'IGN, en français."""
    instruction = etape.get("instruction") or {}
    genre = instruction.get("type") or ""
    sens = instruction.get("modifier") or ""
    nom = nom_de_voie((etape.get("attributes") or {}).get("name"))
    sur = f" sur {nom}" if nom else ""
    vers = f" vers {nom}" if nom else ""
    direction = DIRECTIONS.get(sens, "")
    cote = "droite" if "right" in sens else "gauche" if "left" in sens else ""
    if sens == "uturn" and genre in ("turn", "end of road", "continue"):
        return "Faites demi-tour" + sur
    if genre == "turn":
        return ("Continuez tout droit" if sens == "straight" or not direction
                else f"Tournez {direction}") + sur
    if genre == "end of road":
        return f"Au bout de la route, tournez {direction or 'comme indiqué'}" + sur
    if genre == "fork":
        return (f"À l'embranchement, gardez la {cote}" if cote else "À l'embranchement, continuez") + vers
    if genre == "merge":
        return "Insérez-vous" + sur
    if genre == "on ramp":
        return "Prenez la bretelle" + (f" {direction}" if cote else "") + vers
    if genre == "off ramp":
        return "Prenez la sortie" + (f" {direction}" if cote else "") + vers
    if genre in ("roundabout", "rotary"):
        sortie = instruction.get("exit")
        if isinstance(sortie, int) and sortie > 0:
            return f"Au rond-point, prenez la {_ordinal(sortie)} sortie" + sur
        return "Au rond-point, continuez" + sur
    if genre == "roundabout turn":
        return f"Au rond-point, tournez {direction or 'comme indiqué'}" + sur
    if genre in ("exit roundabout", "exit rotary"):
        return "Quittez le rond-point" + sur
    if genre == "arrive":
        return f"La station est sur votre {cote}" if cote else "Vous êtes à la station"
    if genre == "depart":
        return "Repartez de la station" + (f" par {nom}" if nom else "")
    if genre == "continue" and cote:
        return f"Continuez {direction}" + sur
    return "Continuez" + sur


def consignes(via, via_km, sortie, retour):
    """Les consignes du chemin de la station, de la sortie au retour sur la route.

    « sortie » et « retour » sont des distances le long du trajet par la
    station. Chaque consigne dit ce qu'il faut faire, et sur quelle distance
    (« km », absent à la station elle-même). La première (role « sortie »)
    est celle qui fait quitter la route ; la dernière (role « retour »), celle
    qui la fait reprendre.
    """
    portions = via.get("portions") or []
    etapes, position = [], 0.0
    for n, portion in enumerate(portions):
        for etape in portion.get("steps") or []:
            longueur = float(etape.get("distance") or 0.0)
            etapes.append((n, position, longueur, etape))
            position += longueur
    if not etapes:
        return []
    echelle = via_km / position if position > 0 else 1.0

    resultat = []
    for n, debut, longueur, etape in etapes:
        debut, fin = debut * echelle, (debut + longueur) * echelle
        genre = (etape.get("instruction") or {}).get("type")
        a_la_station = (genre == "arrive" and n == 0) or (genre == "depart" and n == 1)
        if (genre == "depart" and n == 0) or (genre == "arrive" and n == len(portions) - 1):
            continue
        if not a_la_station and debut >= retour - TOLERANCE_KM:
            resultat.append({"texte": texte(etape), "km": None, "role": "retour"})
            break
        if not a_la_station and fin <= sortie + TOLERANCE_KM:
            continue
        km = max(0.0, min(fin, retour) - max(debut, sortie))
        if genre == "new name" and resultat and resultat[-1]["km"] is not None:
            resultat[-1]["km"] = round(resultat[-1]["km"] + km, 2)
            continue
        resultat.append({"texte": texte(etape), "km": round(km, 2) if km > 0 else None,
                         "role": "station" if a_la_station else None})
    else:
        resultat.append({"texte": "Vous retrouvez votre route", "km": None, "role": "retour"})
    premiere = next((c for c in resultat if c["role"] is None), None)
    if premiere:
        premiere["role"] = "sortie"
    return resultat
