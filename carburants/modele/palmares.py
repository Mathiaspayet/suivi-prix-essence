"""Palmarès reconstitué : ce qu'aurait annoncé le modèle s'il avait tourné.

Sans cela, le bilan resterait vide plusieurs semaines après l'installation :
une prévision à trente jours ne peut être jugée qu'un mois plus tard.

**La règle absolue est de ne jamais employer une donnée postérieure à la date
simulée.** Le modèle est donc réentraîné au début de chaque mois sur le seul
passé disponible à ce moment-là, puis rend ses prévisions pour les jours du
mois. C'est exactement ce qu'il aurait fait s'il avait tourné à l'époque — en
un peu moins bien même, puisqu'en service réel il se réajuste chaque jour et
non chaque mois.

**Une première reconstitution a enfreint cette règle sans le savoir.** Elle
voyait les cours du pétrole du jour même, quand ils ne paraissent qu'une fois
par semaine : elle mesurait un outil qui n'existait pas. Ces prévisions-là
portent l'origine
« reconstituee » ; elles sont écartées et refaites avec les cours tels que
publiés (origine « reconstituee_v2 »). Les prévisions réellement rendues jour
après jour (« directe ») ne sont jamais touchées : c'est l'historique de ce que
la page a vraiment affiché.
"""
import datetime as dt
import math

import numpy as np

from carburants import base, config
from carburants.modele import caracteristiques, entrainement

ORIGINE = "reconstituee_v2"
ORIGINE_BIAISEE = "reconstituee"
MOIS_PAR_DEFAUT = 18


def debuts_de_mois(depuis, jusqu_a):
    """Liste les premiers jours de mois entre deux dates."""
    jalons, courant = [], dt.date(depuis.year, depuis.month, 1)
    while courant < jusqu_a:
        jalons.append(courant)
        courant = dt.date(courant.year + courant.month // 12,
                          courant.month % 12 + 1, 1)
    return jalons


def _jours_deja_prevus(carburant, horizon):
    with base.connexion() as cx:
        return {
            l[0] for l in cx.execute(
                """SELECT date_calcul FROM prevision
                   WHERE carburant = ? AND horizon_jours = ?""",
                (carburant, horizon),
            )
        }


def reconstituer(carburant, horizon, nb_mois, journal=print):
    """Prévisions qu'aurait rendues le modèle retenu, mois par mois.

    Les jours qui ont déjà une prévision sont laissés tels quels : une
    prévision réellement rendue ne se remplace pas par une simulation.
    """
    paquet = entrainement.charger(carburant, horizon)
    if paquet is None:
        journal(f"  {carburant} {horizon}j : aucun modèle, ignoré")
        return []
    methode = paquet["methode"]
    mesures = paquet["mesures"]

    tableau = caracteristiques.construire(carburant, horizon)
    X, y, dates = caracteristiques.separer(tableau)
    if len(X) < 500:
        return []

    deja = _jours_deja_prevus(carburant, horizon)
    fin = dates[-1].date()
    depart = fin - dt.timedelta(days=30 * nb_mois)
    amplitude = mesures["amplitude_mediane_cts"] / 100
    lignes = []

    for jalon in debuts_de_mois(depart, fin):
        borne = np.datetime64(jalon.isoformat())
        # Tout ce qui précède le jalon, et uniquement cela. La cible portant
        # sur « horizon » jours plus tard, on retire aussi cette marge :
        # sans quoi les derniers exemples d'entraînement renseigneraient déjà
        # sur les jours à prévoir.
        avant = dates < (borne - np.timedelta64(horizon, "D"))
        apres = (dates >= borne) & (dates < borne + np.timedelta64(31, "D"))
        if avant.sum() < 400 or apres.sum() == 0:
            continue

        if methode == "momentum":
            justesse = mesures["justesse_momentum"] / 100
            monte = X.loc[apres, "var_pompe_7j"].to_numpy() > 0
            probabilites = np.where(monte, justesse, 1 - justesse)
        else:
            modele = entrainement.fabriquer(methode)
            modele.fit(X[avant], (y[avant] > 0).astype(int))
            probabilites = modele.predict_proba(X[apres])[:, 1]

        # Le correcteur de confiance s'applique ici comme il s'appliquera en
        # service : sans cela le palmarès mesurerait une confiance que
        # l'utilisateur ne verra jamais.
        probabilites = entrainement._appliquer_calibrateur(
            paquet.get("calibrateur"), probabilites
        )

        prix = tableau["prix"]
        for date, probabilite in zip(dates[apres], probabilites):
            jour = date.date()
            if jour.isoformat() in deja:
                continue
            prix_actuel = float(prix.loc[date])
            sens = 1 if probabilite >= 0.5 else -1
            lignes.append((
                jour.isoformat(), carburant, horizon,
                (jour + dt.timedelta(days=horizon)).isoformat(),
                round(prix_actuel, 3), round(prix_actuel + sens * amplitude, 3),
                round(float(probabilite) * 100, 1),
                "hausse" if sens > 0 else "baisse", methode, ORIGINE,
            ))
    return lignes


def reconstituer_tout(nb_mois=MOIS_PAR_DEFAUT, journal=print):
    """Reconstitue le palmarès de chaque carburant et horizon, puis le juge."""
    total = 0
    for carburant in config.CARBURANTS:
        for horizon in config.HORIZONS_JOURS:
            lignes = reconstituer(carburant, horizon, nb_mois, journal)
            if lignes:
                base.enregistrer_previsions(lignes)
                total += len(lignes)
            journal(f"  {carburant:7} {horizon:2}j : {len(lignes):5} prévisions reconstituées")
    base.evaluer_previsions(journal)
    return total


def palmares_biaise():
    """Nombre de prévisions reconstituées avec les cours du jour même."""
    with base.connexion() as cx:
        return cx.execute(
            "SELECT COUNT(*) FROM prevision WHERE origine = ?", (ORIGINE_BIAISEE,)
        ).fetchone()[0]


def refaire_si_biaise(journal=print):
    """Remplace un palmarès reconstitué par l'ancienne méthode, s'il y en a un.

    Les modèles doivent être à jour : la reconstitution emploie la méthode que
    chacun a retenue. Elle couvre la même période que l'ancienne.
    """
    with base.connexion() as cx:
        debut = cx.execute(
            "SELECT MIN(date_calcul) FROM prevision WHERE origine = ?", (ORIGINE_BIAISEE,)
        ).fetchone()[0]
        if debut is None:
            return 0
        supprimees = cx.execute(
            "DELETE FROM prevision WHERE origine = ?", (ORIGINE_BIAISEE,)
        ).rowcount
    journal(f"  palmarès : {supprimees} prévisions reconstituées avec les cours du "
            f"jour même écartées ; reconstitution honnête en cours")
    nb_mois = max(1, math.ceil((dt.date.today() - dt.date.fromisoformat(debut)).days / 30))
    return reconstituer_tout(nb_mois, journal)
