"""Itinéraires routiers et recherche d'adresses, par les services de l'IGN.

L'Institut national de l'information géographique (IGN) met à disposition, sur
sa « Géoplateforme », un calcul d'itinéraire et une recherche d'adresses
gratuits et sans inscription. Ils s'appuient sur la BD TOPO, la base routière
de référence en France : c'est ce qui se fait de plus juste pour nos routes.

Deux usages ici :

- tracer le trajet complet, découpé en tronçons dont on connaît la vitesse
  (pour estimer la consommation) et le nom (pour savoir si l'on est sur
  autoroute) ;
- mesurer le détour exact qu'impose une station : on calcule le trajet en y
  passant, et l'on retranche le trajet direct.
"""
from dataclasses import dataclass
import csv
import io
import json
import math
import re
import threading

import httpx
import numpy as np

URL_ITINERAIRE = "https://data.geopf.fr/navigation/itineraire"
URL_GEOCODAGE = "https://data.geopf.fr/geocodage/search"

# Au-delà de cette vitesse moyenne, un tronçon est une voie rapide : la
# consommation y est celle de l'autoroute. La vitesse dit mieux que le nom ce
# que consomme la voiture — une autoroute urbaine embouteillée se roule comme
# une nationale, une deux-fois-deux voies à 110 comme une autoroute.
VITESSE_VOIE_RAPIDE = 95.0

# Un tronçon dont le nom évoque une autoroute (« Autoroute des Estuaires »,
# « A 63 »). Sert à savoir si les stations d'aire d'autoroute sont accessibles.
MOTIF_AUTOROUTE = re.compile(r"autoroute|\bA\s?\d{1,3}\b", re.IGNORECASE)


class ServiceIndisponible(RuntimeError):
    """Le service de l'IGN n'a pas répondu, ou pas comme prévu."""


@dataclass
class Itineraire:
    """Un trajet routier, sous la forme d'une ligne brisée.

    - points : tableau (n, 2) de latitudes et longitudes ;
    - cumul_km : distance parcourue depuis le départ, à chaque point ;
    - rapide : pour chacun des n−1 tronçons, voie rapide ou non ;
    - autoroute : pour chacun des n−1 tronçons, autoroute ou non ;
    - distance_km, duree_min : totaux annoncés par l'IGN.
    """
    points: np.ndarray
    cumul_km: np.ndarray
    rapide: np.ndarray
    autoroute: np.ndarray
    distance_km: float
    duree_min: float
    # Calculé en évitant les autoroutes : les détours se mesurent de même.
    eviter_autoroutes: bool = False

    def km_sur_voie_rapide(self):
        longueurs = np.diff(self.cumul_km)
        return float(longueurs[self.rapide].sum())

    def point_a(self, km):
        """Coordonnées (lat, lon) du point situé à « km » du départ."""
        km = min(max(km, 0.0), float(self.cumul_km[-1]))
        i = int(np.searchsorted(self.cumul_km, km, side="right")) - 1
        i = min(max(i, 0), len(self.points) - 2)
        longueur = self.cumul_km[i + 1] - self.cumul_km[i]
        t = 0.0 if longueur <= 0 else (km - self.cumul_km[i]) / longueur
        lat = self.points[i, 0] + t * (self.points[i + 1, 0] - self.points[i, 0])
        lon = self.points[i, 1] + t * (self.points[i + 1, 1] - self.points[i, 1])
        return float(lat), float(lon)

    def troncon_a(self, km):
        """Indice du tronçon situé à « km » du départ."""
        i = int(np.searchsorted(self.cumul_km, km, side="right")) - 1
        return min(max(i, 0), len(self.points) - 2)

    def simplifie(self, nb_max=600):
        """Une version allégée des points, pour l'affichage sur la carte."""
        if len(self.points) <= nb_max:
            return self.points.tolist()
        indices = np.unique(np.linspace(0, len(self.points) - 1, nb_max).astype(int))
        return self.points[indices].round(5).tolist()


def distance_km(lat1, lon1, lat2, lon2):
    """Distance à vol d'oiseau (formule de haversine), vectorisée."""
    rayon = 6371.0088
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dlat = p2 - p1
    dlon = np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dlat / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlon / 2) ** 2
    return 2 * rayon * np.arcsin(np.sqrt(np.minimum(a, 1.0)))


def lire_reponse(donnees):
    """Transforme la réponse de l'IGN en Itineraire.

    La réponse décrit le trajet par « étapes » (une par changement de route),
    chacune avec sa géométrie, sa distance, sa durée et le nom de la voie. On
    les met bout à bout, et chaque tronçon hérite de la vitesse et du nom de
    son étape. Les distances de chaque étape sont recalées sur celles de
    l'IGN, calculées sur le réseau routier, plutôt que sur nos segments droits.
    """
    try:
        etapes = [e for portion in donnees["portions"] for e in portion["steps"]]
        distance_totale = float(donnees["distance"])
        duree_totale = float(donnees["duration"])
    except (KeyError, TypeError, ValueError) as erreur:
        raise ServiceIndisponible(f"Réponse d'itinéraire inattendue ({erreur}).")

    points, cumul, rapide, autoroute = [], [0.0], [], []
    for etape in etapes:
        coordonnees = (etape.get("geometry") or {}).get("coordinates") or []
        if len(coordonnees) < 2:
            continue
        lat = np.array([c[1] for c in coordonnees], dtype=float)
        lon = np.array([c[0] for c in coordonnees], dtype=float)
        longueurs = distance_km(lat[:-1], lon[:-1], lat[1:], lon[1:])
        total = float(longueurs.sum())
        annoncee = float(etape.get("distance") or 0.0)
        if total > 0 and annoncee > 0:
            longueurs = longueurs * (annoncee / total)
        duree = float(etape.get("duration") or 0.0)
        vitesse = annoncee / (duree / 60) if duree > 0 else 0.0
        nom = ((etape.get("attributes") or {}).get("name") or {})
        nom = nom if isinstance(nom, str) else str(nom.get("name", "") if isinstance(nom, dict) else "")
        if not points:
            points.append((lat[0], lon[0]))
        for i in range(1, len(lat)):
            points.append((lat[i], lon[i]))
            cumul.append(cumul[-1] + float(longueurs[i - 1]))
            rapide.append(vitesse >= VITESSE_VOIE_RAPIDE)
            autoroute.append(bool(MOTIF_AUTOROUTE.search(nom)))

    if len(points) < 2:
        raise ServiceIndisponible("Itinéraire vide.")
    return Itineraire(
        points=np.array(points),
        cumul_km=np.array(cumul),
        rapide=np.array(rapide, dtype=bool),
        autoroute=np.array(autoroute, dtype=bool),
        distance_km=distance_totale,
        duree_min=duree_totale,
    )


# Les itinéraires déjà calculés, pour ne pas solliciter l'IGN à chaque
# réglage modifié dans la page : seuls le niveau ou la consommation changent,
# le trajet reste le même. Le cache est borné et protégé contre les accès
# simultanés.
# Une même demande faite deux fois en même temps (par deux mesures de détour
# menées en parallèle) n'est envoyée qu'une fois : la seconde attend la
# réponse de la première (« _en_cours »).
_cache = {}
_en_cours = {}
_verrou = threading.Lock()
TAILLE_CACHE = 300


def _demander(parametres, delai=30.0):
    cle = tuple(sorted(parametres.items()))
    while True:
        with _verrou:
            if cle in _cache:
                return _cache[cle]
            attente = _en_cours.get(cle)
            if attente is None:
                attente = _en_cours[cle] = threading.Event()
                break
        # La même demande est en route : on attend sa réponse. Si elle
        # échoue, on la refait soi-même (tour suivant de la boucle).
        attente.wait(delai + 5)
    try:
        return _envoyer(cle, parametres, delai)
    finally:
        with _verrou:
            _en_cours.pop(cle, None)
        attente.set()


def _envoyer(cle, parametres, delai):
    try:
        reponse = httpx.get(URL_ITINERAIRE, params=parametres, timeout=delai)
    except httpx.HTTPError as erreur:
        raise ServiceIndisponible(f"Le calcul d'itinéraire de l'IGN ne répond pas ({erreur}).")
    if reponse.status_code != 200:
        message = ""
        try:
            message = reponse.json().get("error", {}).get("message", "")
        except Exception:
            pass
        raise ServiceIndisponible(
            f"Le calcul d'itinéraire de l'IGN a refusé la demande ({reponse.status_code}"
            f"{' : ' + message.strip() if message else ''})."
        )
    donnees = reponse.json()
    with _verrou:
        if len(_cache) >= TAILLE_CACHE:
            _cache.pop(next(iter(_cache)))
        _cache[cle] = donnees
    return donnees


def _parametres(depart, arrivee, etapes=(), eviter_autoroutes=False, details=True):
    parametres = {
        "resource": "bdtopo-osrm",
        "profile": "car",
        "optimization": "fastest",
        "start": f"{depart[1]:.6f},{depart[0]:.6f}",
        "end": f"{arrivee[1]:.6f},{arrivee[0]:.6f}",
        "geometryFormat": "geojson",
        "getSteps": "true" if details else "false",
        "distanceUnit": "kilometer",
        "timeUnit": "minute",
    }
    if etapes:
        parametres["intermediates"] = "|".join(f"{lon:.6f},{lat:.6f}" for lat, lon in etapes)
    if eviter_autoroutes:
        parametres["constraints"] = '{"constraintType":"banned","key":"waytype","operator":"=","value":"autoroute"}'
    return parametres


def calculer(depart, arrivee, eviter_autoroutes=False):
    """Itinéraire le plus rapide entre deux points (latitude, longitude)."""
    trajet = lire_reponse(_demander(_parametres(depart, arrivee,
                                                eviter_autoroutes=eviter_autoroutes)))
    trajet.eviter_autoroutes = bool(eviter_autoroutes)
    return trajet


def reponse(depart, arrivee, etapes=(), eviter_autoroutes=False, details=False):
    """La réponse de l'IGN telle quelle, pour un trajet entre deux points,
    éventuellement par des points intermédiaires : distance, durée, tracé
    (« geometry ») et, avec « details », les consignes de conduite étape par
    étape. Voir carburants/trajet/acces.py."""
    return _demander(_parametres(depart, arrivee, etapes=etapes,
                                 eviter_autoroutes=eviter_autoroutes, details=details))


# Une station qui n'est pas sur une aire n'est pas desservie par l'autoroute,
# même si elle la borde. Le calcul d'itinéraire la rattache pourtant à la route
# la plus proche, qui peut être l'autoroute : le détour paraîtrait nul. On la
# rattache donc d'abord à la route la plus proche qui ne soit ni une autoroute
# ni une bretelle. Seul le calculateur « bdtopo-pgr » de l'IGN sait exclure
# ces natures de route.
NATURES_INACCESSIBLES = ("type_autoroutier", "bretelle")
ECART_ACCROCHE_MAXI_KM = 0.5


def accrocher_hors_autoroute(point):
    """Le point de la route ordinaire la plus proche (ni autoroute ni bretelle).

    Renvoie le point donné tel quel si l'IGN ne trouve rien de proche.
    """
    parametres = _parametres(point, point, details=False)
    parametres["resource"] = "bdtopo-pgr"
    parametres["constraints"] = "|".join(
        json.dumps({"constraintType": "banned", "key": "nature", "operator": "=", "value": n})
        for n in NATURES_INACCESSIBLES)
    try:
        lon, lat = _demander(parametres)["geometry"]["coordinates"][0][:2]
        lat, lon = float(lat), float(lon)
    except (KeyError, IndexError, TypeError, ValueError):
        return point
    if float(distance_km(point[0], point[1], lat, lon)) > ECART_ACCROCHE_MAXI_KM:
        return point
    return lat, lon


# Une adresse retrouvée au numéro près, et pas trop loin du point donné par le
# fichier officiel : au-delà, c'est probablement une homonyme.
ECART_ADRESSE_MAXI_KM = 0.4
SCORE_ADRESSE_MINI = 0.6
TAILLE_CACHE_ADRESSES = 5000
_adresses = {}


def _cle_adresse(adresse, pres_de):
    return (adresse, round(float(pres_de[0]), 5), round(float(pres_de[1]), 5))


def _retenir(pres_de, nature, score, lat, lon):
    """La position trouvée, si elle est assez sûre (voir plus haut), sinon None."""
    try:
        lat, lon, score = float(lat), float(lon), float(score or 0)
    except (TypeError, ValueError):
        return None
    if nature != "housenumber" or score < SCORE_ADRESSE_MINI:
        return None
    if float(distance_km(pres_de[0], pres_de[1], lat, lon)) > ECART_ADRESSE_MAXI_KM:
        return None
    return lat, lon


def _memoriser_adresse(cle, trouve):
    with _verrou:
        if len(_adresses) >= TAILLE_CACHE_ADRESSES:
            _adresses.pop(next(iter(_adresses)))
        _adresses[cle] = trouve


def localiser_adresse(adresse, pres_de):
    """Position d'une adresse au numéro près, ou None.

    Le service d'adresses de l'IGN (Base adresse nationale) place chaque
    numéro au bord de sa rue. On ne retient qu'un numéro trouvé avec un bon
    score, à moins de ECART_ADRESSE_MAXI_KM du point « pres_de ».
    """
    cle = _cle_adresse(adresse, pres_de)
    with _verrou:
        if cle in _adresses:
            return _adresses[cle]
    try:
        reponse = httpx.get(URL_GEOCODAGE, params={
            "q": adresse, "limit": 1, "lat": pres_de[0], "lon": pres_de[1]}, timeout=15.0)
        reponse.raise_for_status()
        elements = reponse.json().get("features", [])
    except (httpx.HTTPError, ValueError):
        return None
    trouve = None
    if elements:
        proprietes = elements[0].get("properties") or {}
        coordonnees = (elements[0].get("geometry") or {}).get("coordinates") or [None, None]
        if len(coordonnees) >= 2:
            trouve = _retenir(pres_de, proprietes.get("type"), proprietes.get("score"),
                              coordonnees[1], coordonnees[0])
    _memoriser_adresse(cle, trouve)
    return trouve


def localiser_adresses(demandes):
    """Localise d'un coup une liste d'adresses : couples (adresse, près de).

    Le service d'adresses accepte un fichier CSV : un seul appel pour toutes
    les stations d'un trajet, au lieu d'un par station. Les réponses vont
    dans la mémoire de localiser_adresse, qui les retrouvera ensuite sans
    rien redemander. En cas d'échec, on ne retient rien : localiser_adresse
    demandera alors chaque adresse à son tour.
    """
    a_faire = {}
    with _verrou:
        for adresse, pres_de in demandes:
            cle = _cle_adresse(adresse, pres_de)
            if adresse and cle not in _adresses:
                a_faire[cle] = (adresse, pres_de)
    if not a_faire:
        return
    a_faire = list(a_faire.items())
    fichier = io.StringIO()
    ecrivain = csv.writer(fichier)
    ecrivain.writerow(["n", "adresse", "lat", "lon"])
    for n, (cle, (adresse, pres_de)) in enumerate(a_faire):
        ecrivain.writerow([n, adresse, f"{pres_de[0]:.6f}", f"{pres_de[1]:.6f}"])
    try:
        reponse = httpx.post(
            URL_GEOCODAGE + "/csv",
            files={"data": ("stations.csv", fichier.getvalue().encode("utf-8"), "text/csv")},
            data={"columns": "adresse", "lat": "lat", "lon": "lon",
                  "result_columns": ["n", "result_type", "result_score", "latitude", "longitude"]},
            timeout=60.0)
        reponse.raise_for_status()
        lignes = list(csv.DictReader(io.StringIO(reponse.text)))
    except (httpx.HTTPError, ValueError, csv.Error):
        return
    for ligne in lignes:
        try:
            cle, (_, pres_de) = a_faire[int(ligne.get("n"))]
        except (TypeError, ValueError, IndexError):
            continue
        _memoriser_adresse(cle, _retenir(pres_de, ligne.get("result_type"), ligne.get("result_score"),
                                         ligne.get("latitude"), ligne.get("longitude")))


def chercher_lieu(texte, limite=6):
    """Communes et adresses correspondant à un texte saisi.

    Le service de l'IGN reprend la Base adresse nationale : on peut taper
    « Bordeaux », « 33000 » ou « 12 rue de la Paix, Pau ».
    """
    texte = (texte or "").strip()
    if len(texte) < 3:
        return []
    try:
        reponse = httpx.get(URL_GEOCODAGE, params={
            "q": texte, "limit": limite, "autocomplete": 1,
        }, timeout=15.0)
        reponse.raise_for_status()
        elements = reponse.json().get("features", [])
    except (httpx.HTTPError, ValueError) as erreur:
        raise ServiceIndisponible(f"La recherche d'adresses de l'IGN ne répond pas ({erreur}).")
    lieux = []
    for e in elements:
        proprietes = e.get("properties") or {}
        coordonnees = (e.get("geometry") or {}).get("coordinates") or []
        if len(coordonnees) < 2:
            continue
        etiquette = proprietes.get("label") or proprietes.get("name") or ""
        contexte = proprietes.get("context") or ""
        lieux.append({
            "nom": etiquette,
            # « 33, Gironde, Nouvelle-Aquitaine » : le nom du département suffit
            # à distinguer deux homonymes.
            "precision": (contexte.split(",")[1].strip() if contexte.count(",") >= 1
                          else contexte.strip()),
            "type": proprietes.get("type", ""),
            "lat": float(coordonnees[1]),
            "lon": float(coordonnees[0]),
        })
    return lieux
