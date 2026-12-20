"""Les stations qui bordent un trajet : où elles se situent, et de quel côté.

Pour chaque station, on cherche le point du trajet le plus proche. On en tire :

- sa **position** : à combien de kilomètres du départ on la croise ;
- son **écart** : sa distance à vol d'oiseau à la route ;
- son **côté** : à droite ou à gauche dans le sens de la marche.

Le côté ne compte que sur autoroute. Une aire de service n'est desservie que
dans un sens : celle d'en face est inaccessible sans faire demi-tour à la
sortie suivante. Comme on roule à droite, seules les stations d'autoroute
situées à droite de la chaussée sont retenues — à l'aller comme au retour, ce
qui fait qu'un aller-retour n'y voit pas les mêmes stations.

Le calcul se fait sur une projection plane locale centrée sur chaque station :
à l'échelle de quelques kilomètres, la courbure de la Terre est négligeable et
la géométrie se réduit à celle d'un plan.
"""
from dataclasses import dataclass

import numpy as np

KM_PAR_DEGRE_LAT = 110.574
KM_PAR_DEGRE_LON_EQUATEUR = 111.320

# Une station d'aire d'autoroute est relevée à quelques centaines de mètres de
# la chaussée au plus : au-delà, ce n'est pas l'autoroute qu'on emprunte qui la
# dessert, mais une autre qui passe à proximité.
ECART_MAXI_AIRE_KM = 0.6

# Parcours sur une aire de service, de la bretelle d'entrée à celle de sortie.
DETOUR_AIRE_KM = 0.5


@dataclass
class Projection:
    position_km: float   # kilomètres depuis le départ jusqu'au point le plus proche
    ecart_km: float      # distance à vol d'oiseau entre la station et la route
    a_droite: bool       # dans le sens de la marche
    troncon: int         # indice du tronçon le plus proche


def projeter(itineraire, latitudes, longitudes, ecart_maxi_km):
    """Projette des stations sur le trajet ; renvoie une Projection ou None par station.

    Les stations plus éloignées de la route que « ecart_maxi_km » reçoivent
    None. Un premier tri grossier, sur un rectangle englobant, évite de
    mesurer la distance de chaque station de France à chaque tronçon.
    """
    latitudes = np.asarray(latitudes, dtype=float)
    longitudes = np.asarray(longitudes, dtype=float)
    points = itineraire.points
    lat1, lon1 = points[:-1, 0], points[:-1, 1]
    lat2, lon2 = points[1:, 0], points[1:, 1]
    longueurs = np.diff(itineraire.cumul_km)

    resultats = [None] * len(latitudes)
    marge_lat = ecart_maxi_km / KM_PAR_DEGRE_LAT
    for k, (lat, lon) in enumerate(zip(latitudes, longitudes)):
        if not (np.isfinite(lat) and np.isfinite(lon)):
            continue
        echelle_lon = KM_PAR_DEGRE_LON_EQUATEUR * np.cos(np.radians(lat))
        marge_lon = ecart_maxi_km / max(echelle_lon, 1e-6)
        proches = (
            (np.minimum(lat1, lat2) - marge_lat <= lat) & (np.maximum(lat1, lat2) + marge_lat >= lat)
            & (np.minimum(lon1, lon2) - marge_lon <= lon) & (np.maximum(lon1, lon2) + marge_lon >= lon)
        )
        indices = np.nonzero(proches)[0]
        if len(indices) == 0:
            continue
        # Coordonnées planes en km, la station à l'origine.
        x1 = (lon1[indices] - lon) * echelle_lon
        y1 = (lat1[indices] - lat) * KM_PAR_DEGRE_LAT
        x2 = (lon2[indices] - lon) * echelle_lon
        y2 = (lat2[indices] - lat) * KM_PAR_DEGRE_LAT
        dx, dy = x2 - x1, y2 - y1
        carre = dx * dx + dy * dy
        with np.errstate(invalid="ignore", divide="ignore"):
            t = np.where(carre > 0, -(x1 * dx + y1 * dy) / carre, 0.0)
        t = np.clip(t, 0.0, 1.0)
        px, py = x1 + t * dx, y1 + t * dy
        distances = np.hypot(px, py)
        meilleur = int(np.argmin(distances))
        if distances[meilleur] > ecart_maxi_km:
            continue
        i = int(indices[meilleur])
        # Produit vectoriel entre le sens de la marche et la direction de la
        # station : positif, la station est à gauche ; négatif, à droite.
        vectoriel = dx[meilleur] * (0 - y1[meilleur]) - dy[meilleur] * (0 - x1[meilleur])
        resultats[k] = Projection(
            position_km=float(itineraire.cumul_km[i] + t[meilleur] * longueurs[i]),
            ecart_km=float(distances[meilleur]),
            a_droite=bool(vectoriel < 0),
            troncon=i,
        )
    return resultats


def accessibilite(itineraire, projection, station_autoroute):
    """Dit si une station est accessible depuis ce trajet, et à quel détour estimé.

    Renvoie (accessible, detour_estime_km, detour_exact) :

    - station d'aire d'autoroute : accessible seulement si l'on roule sur
      voie rapide à cet endroit, qu'elle borde la chaussée et qu'elle est à
      droite. Le détour, le passage sur l'aire, est connu d'avance ;
    - autre station : toujours candidate, avec un détour **estimé** à
      l'aller-retour à vol d'oiseau, majoré de 30 % pour les sinuosités. Ce
      n'est qu'une première approximation, remplacée par le détour mesuré sur
      la route pour toute station que le calcul envisage de retenir.
    """
    troncon = projection.troncon
    sur_voie_rapide = bool(itineraire.rapide[troncon] or itineraire.autoroute[troncon])
    if station_autoroute:
        accessible = (sur_voie_rapide and projection.a_droite
                      and projection.ecart_km <= ECART_MAXI_AIRE_KM)
        return accessible, DETOUR_AIRE_KM, True
    return True, 2 * projection.ecart_km * 1.3, False
