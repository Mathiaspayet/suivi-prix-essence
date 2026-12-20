"""Construction du tableau qui servira à entraîner le modèle.

Le principe d'un modèle de prévision : on lui montre des milliers de situations
passées sous la forme « voilà ce qu'on savait ce jour-là (les *caractéristiques*),
voilà ce qui s'est produit ensuite (la *cible*) », et il en tire des régularités.

Deux règles gouvernent tout ce module :

1. **Ne jamais utiliser une information du futur.** Une caractéristique calculée
   au jour J ne doit dépendre que de données connues au jour J. C'est l'erreur
   classique en prévision : elle donne des résultats spectaculaires à
   l'entraînement, et parfaitement inutiles en vrai.

2. **Prévoir la variation, pas le niveau.** Si l'on demande au modèle le prix
   dans 15 jours, il répondra « à peu près celui d'aujourd'hui » et affichera
   une précision flatteuse sans rien apporter. En lui demandant *de combien* le
   prix va bouger, on l'oblige à produire une information réellement nouvelle.

La première règle a longtemps été mal appliquée, et l'erreur mérite d'être
racontée. Les cotations du pétrole ne sont publiées qu'**une fois par
semaine** (le mercredi, jusqu'au mardi) et le taux de change de la FRED le
lundi soir. Le modèle apprenait pourtant avec les cours du jour même, quand la
prévision réelle ne disposait que de cours vieux de deux à dix jours. Mesuré
en décembre 2026 sur vingt-cinq périodes : la justesse annoncée (76 % sur le
gazole à sept jours) tombait à 65 % en usage réel — sous la simple règle
« la tendance se poursuit » (72 %), et cela dans les douze cas étudiés.

D'où deux corrections. Chaque cotation est désormais vue **telle qu'elle
était publiée** le jour du calcul, à l'apprentissage comme à la prévision.
Et le modèle reçoit une donnée fraîche qui ne dépend d'aucune publication
hebdomadaire : la **diffusion** des mouvements de prix entre stations (voir
`construire`). Ensemble, elles portent le gazole à sept jours à 77 % en
conditions réelles, et le SP95 à 83 %, contre 74 et 77 % pour la règle de
tendance (validation de décembre 2026).
"""
import datetime as dt

import numpy as np
import pandas as pd

from carburants import base, config

# --- Ce qu'on savait vraiment ce jour-là ------------------------------------
# Les prix d'une journée ne sont complets que le lendemain matin, quand la
# collecte de 11 h télécharge l'archive. La ligne du jour J est donc calculée
# le matin de J+1, et voit les cotations publiées à ce moment-là. Ces tables
# donnent, selon le jour de ce matin-là (lundi = 0), l'âge en jours de la
# dernière cotation disponible.
#
# Pétrole (EIA, recopiée par la FRED) : publication le mercredi vers 17 h,
# jusqu'au mardi. Le jeudi matin, on connaît donc le mardi (2 jours) ; le
# mercredi matin, encore le mardi précédent (8 jours).
RETARD_PETROLE = {0: 6, 1: 7, 2: 8, 3: 2, 4: 3, 5: 4, 6: 5}
# Euro/dollar (BCE) : publié chaque jour ouvré vers 16 h. Le matin, on connaît
# la veille ; le lundi, le vendredi.
RETARD_CHANGE = {0: 3, 1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 2}


def telle_que_publiee(serie, calendrier, retards):
    """Valeur d'une cotation telle qu'on la connaissait le lendemain de chaque jour.

    « serie » est indexée par date de cotation ; le résultat l'est par jour du
    calendrier. Un retard de publication imprévu ne fausse rien : on reprend
    simplement la dernière valeur parue.
    """
    serie = serie.dropna().sort_index()
    lendemain = calendrier + pd.Timedelta(days=1)
    publiee_le = lendemain - pd.to_timedelta(
        [retards[jour] for jour in lendemain.weekday], unit="D"
    )
    if serie.empty:
        return pd.Series(np.nan, index=calendrier)
    complete = serie.reindex(serie.index.union(publiee_le.unique())).ffill()
    return pd.Series(complete.reindex(publiee_le).values, index=calendrier)


def charger_series(carburant, aujourdhui=None, pour_le_modele=True):
    """Assemble, jour par jour, le prix à la pompe et les données de marché.

    Pour le modèle, chaque cotation y figure telle qu'elle était publiée au
    moment du calcul (voir `telle_que_publiee`), jamais avec la valeur apprise
    plus tard. Le jour même est écarté : l'archive téléchargée le matin ne
    contient encore presque aucun relevé du jour, et sa moyenne ne serait que
    celle de la veille recopiée. « aujourdhui » sert aux essais.

    Pour un graphique (pour_le_modele=False), chaque cotation reste à sa date
    réelle : c'est la seule façon de voir le délai de répercussion.

    Dans les deux cas, les week-ends et jours fériés reprennent la dernière
    cotation connue.
    """
    with base.connexion() as cx:
        pompe = pd.read_sql_query(
            """SELECT date, prix_moyen, nb_stations FROM prix_national
               WHERE carburant = ? ORDER BY date""",
            cx, params=(carburant,), parse_dates=["date"],
        )
        marche_brut = pd.read_sql_query(
            "SELECT date, indicateur, valeur FROM marche ORDER BY date",
            cx, parse_dates=["date"],
        )
        diffusion = pd.read_sql_query(
            """SELECT date, nb_stations, hausses_1j, baisses_1j, hausses_7j,
                      baisses_7j
               FROM diffusion WHERE carburant = ? ORDER BY date""",
            cx, params=(carburant,), parse_dates=["date"],
        )

    if pour_le_modele:
        aujourdhui = pd.Timestamp(aujourdhui or dt.date.today())
        pompe = pompe[pompe["date"] < aujourdhui]
    if pompe.empty:
        raise ValueError(f"Aucune donnée en base pour le carburant {carburant!r}")

    pompe = pompe.set_index("date")
    marche = marche_brut.pivot(index="date", columns="indicateur", values="valeur")

    # Calendrier continu, du premier au dernier jour connu à la pompe.
    calendrier = pd.date_range(pompe.index.min(), pompe.index.max(), freq="D")
    tableau = pd.DataFrame(index=calendrier)
    tableau["prix"] = pompe["prix_moyen"].reindex(calendrier)
    tableau["nb_stations"] = pompe["nb_stations"].reindex(calendrier)

    def cotation(colonne):
        if colonne not in marche.columns:
            return pd.Series(np.nan, index=calendrier)
        if not pour_le_modele:
            return marche[colonne].reindex(calendrier).ffill()
        retards = RETARD_CHANGE if colonne == "eurusd" else RETARD_PETROLE
        return telle_que_publiee(marche[colonne], calendrier, retards)

    tableau["brent_usd"] = cotation("brent_usd")
    tableau["eurusd"] = cotation("eurusd")

    # Le coût de la matière première contenue dans un litre.
    tableau["brent_eur_l"] = (
        tableau["brent_usd"] / tableau["eurusd"] / config.LITRES_PAR_BARIL
    )

    # Le carburant de gros correspondant, quand il en existe un. C'est lui que
    # la station achète réellement, et il explique mieux le prix affiché que le
    # baril de brut. L'E85 et le GPLc n'en ont pas : ils relèvent d'autres
    # marchés que le pétrole.
    serie_raffinee = config.RAFFINE_PAR_CARBURANT.get(carburant)
    if serie_raffinee and serie_raffinee in marche.columns:
        tableau["raffine_eur_l"] = (
            cotation(serie_raffinee) / tableau["eurusd"] / config.LITRES_PAR_GALLON
        )
    else:
        tableau["raffine_eur_l"] = np.nan

    # Diffusion des mouvements entre stations (comptes bruts, voir construire).
    diffusion = diffusion.set_index("date").reindex(calendrier)
    for colonne in ("nb_stations", "hausses_1j", "baisses_1j", "hausses_7j", "baisses_7j"):
        tableau[f"dif_{colonne}"] = diffusion[colonne]
    return tableau


COLONNES_DIFFUSION = ["dif_1j", "dif_3j", "dif_large_7j", "dif_activite_7j"]


def construire(carburant, horizon, aujourdhui=None):
    """Produit le tableau (caractéristiques + cible) pour un horizon donné.

    « horizon » est le nombre de jours d'avance : 7, 14 ou 30.
    """
    t = charger_series(carburant, aujourdhui)

    # --- L'écart à la pompe -------------------------------------------------
    # Différence entre le prix affiché et le coût de la matière première.
    # Il représente les taxes et les marges. Les taxes bougeant peu, cet écart
    # oscille autour d'une valeur d'équilibre : quand il s'en éloigne beaucoup,
    # il a tendance à y revenir. C'est le signal le plus utile du modèle.
    t["ecart"] = t["prix"] - t["brent_eur_l"]

    # Position de l'écart par rapport à son habitude récente, exprimée en
    # écarts-types. Une valeur de +2 signifie « les marges sont
    # exceptionnellement élevées » — donc une baisse probable ; -2 l'inverse.
    moyenne_ecart = t["ecart"].rolling(90, min_periods=30).mean()
    ecart_type = t["ecart"].rolling(90, min_periods=30).std()
    t["ecart_normalise"] = (t["ecart"] - moyenne_ecart) / ecart_type.replace(0, np.nan)

    # --- Dynamique récente --------------------------------------------------
    # Délai de répercussion mesuré sur 2019-2026 : la variation hebdomadaire à
    # la pompe épouse le mieux celle du baril décalée de **quatre jours**
    # (corrélation 0,68), et le lien s'éteint au-delà de deux semaines. La
    # répercussion française est donc rapide — bien plus que ne le laisse
    # entendre la littérature sur l'effet « fusée et plume », écrite à une
    # époque où les prix n'étaient pas publiés quotidiennement. Les fenêtres
    # courtes sont par conséquent les plus informatives ; les longues servent
    # surtout à situer la tendance de fond.
    for jours in (7, 14, 30, 60):
        t[f"var_brent_{jours}j"] = t["brent_eur_l"].diff(jours)
        t[f"var_pompe_{jours}j"] = t["prix"].diff(jours)

    # Part de la hausse du baril déjà répercutée à la pompe. Si le baril a
    # monté de 10 centimes et la pompe de 2, il reste 8 centimes « en attente ».
    t["rattrapage_en_attente"] = t["var_brent_30j"] - t["var_pompe_30j"]

    # --- Le carburant de gros ------------------------------------------------
    # Mesuré : ses variations expliquent mieux le prix à la pompe que celles du
    # baril (corrélation 0,65 contre 0,62 sur le gazole), et l'ajouter fait
    # gagner environ deux points de justesse. Faute de cotation pour un
    # carburant, les colonnes restent vides et le modèle s'en passe.
    if t["raffine_eur_l"].notna().any():
        for jours in (7, 14, 30):
            t[f"var_raffine_{jours}j"] = t["raffine_eur_l"].diff(jours)
    else:
        for jours in (7, 14, 30):
            t[f"var_raffine_{jours}j"] = 0.0
        t["raffine_eur_l"] = 0.0

    # Agitation du marché : une forte volatilité rend toute prévision plus fragile.
    t["volatilite_brent_30j"] = t["brent_eur_l"].diff().rolling(30).std()

    # Effet du change seul, isolé du prix du pétrole.
    t["var_eurusd_30j"] = t["eurusd"].diff(30)

    # --- La diffusion entre stations ----------------------------------------
    # Les stations ne changent pas leurs prix ensemble : une hausse du marché
    # gagne le pays en une à deux semaines, enseigne après enseigne. La part
    # des stations qui ont déjà bougé dit donc où en est le mouvement — et ce
    # qui reste à venir pour les autres. C'est la seule information fraîche du
    # modèle, puisqu'elle se lit dans les prix de la veille, quand les cours du
    # pétrole ont jusqu'à huit jours de retard. Mesuré sur 2022-2026, elle
    # fait gagner de quatre à sept points à sept jours.
    #
    # Chaque compte est rapporté au nombre de stations connues ce jour-là.
    stations = t["dif_nb_stations"].where(t["dif_nb_stations"] > 0)
    solde_1j = (t["dif_hausses_1j"] - t["dif_baisses_1j"]) / stations
    t["dif_1j"] = solde_1j
    t["dif_3j"] = solde_1j.rolling(3).sum()
    t["dif_large_7j"] = (t["dif_hausses_7j"] - t["dif_baisses_7j"]) / stations
    t["dif_activite_7j"] = (
        (t["dif_hausses_1j"] + t["dif_baisses_1j"]) / stations
    ).rolling(7).sum()
    # Chaque archive annuelle repart de zéro : les premiers jours de janvier,
    # on ignore le prix de la veille de presque toutes les stations, et les
    # comptes seraient faux. Ces jours-là restent sans valeur.
    t.loc[t.index.dayofyear <= 8, COLONNES_DIFFUSION] = np.nan

    # --- Saisonnalité -------------------------------------------------------
    # La demande de carburant varie au fil de l'année (départs en vacances,
    # chauffage). Encodée par un sinus et un cosinus pour que décembre et
    # janvier restent voisins, ce qu'un simple numéro de mois ne traduirait pas.
    jour_annee = t.index.dayofyear
    t["saison_sin"] = np.sin(2 * np.pi * jour_annee / 365.25)
    t["saison_cos"] = np.cos(2 * np.pi * jour_annee / 365.25)

    # --- La cible -----------------------------------------------------------
    # De combien le prix aura-t-il bougé dans « horizon » jours ?
    # shift(-horizon) va chercher une valeur future : c'est la seule colonne
    # autorisée à le faire, puisque c'est précisément ce qu'on cherche à prévoir.
    t["cible"] = t["prix"].shift(-horizon) - t["prix"]

    return t


COLONNES_CARACTERISTIQUES = [
    "brent_eur_l",
    "ecart",
    "ecart_normalise",
    "var_brent_7j", "var_brent_14j", "var_brent_30j", "var_brent_60j",
    "var_pompe_7j", "var_pompe_14j", "var_pompe_30j", "var_pompe_60j",
    "raffine_eur_l",
    "var_raffine_7j", "var_raffine_14j", "var_raffine_30j",
    "rattrapage_en_attente",
    "volatilite_brent_30j",
    "var_eurusd_30j",
    "saison_sin", "saison_cos",
    *COLONNES_DIFFUSION,
]


def separer(tableau, pour_entrainement=True):
    """Sépare le tableau en caractéristiques (X) et cible (y).

    Avec pour_entrainement=True, on ne garde que les jours complets : ceux dont
    on connaît à la fois toutes les caractéristiques et le résultat futur.

    Pour prévoir, la diffusion manquante des premiers jours de janvier est
    remplacée par sa valeur habituelle (la médiane) : mieux vaut une prévision
    privée de cette information que pas de prévision du tout.
    """
    colonnes = COLONNES_CARACTERISTIQUES
    if pour_entrainement:
        complet = tableau.dropna(subset=colonnes + ["cible"])
        return complet[colonnes], complet["cible"], complet.index
    tableau = tableau.copy()
    tableau[COLONNES_DIFFUSION] = tableau[COLONNES_DIFFUSION].fillna(
        tableau[COLONNES_DIFFUSION].median()
    )
    complet = tableau.dropna(subset=colonnes)
    return complet[colonnes], None, complet.index
