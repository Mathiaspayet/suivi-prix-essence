"""Données de marché : baril de Brent et taux de change euro/dollar.

Les séries viennent de la FRED (base de données économiques de la Réserve
fédérale de Saint-Louis), en CSV et sans clé d'API. Le Brent est coté en
dollars par baril ; pour le comparer au prix à la pompe il faut donc à la fois
le convertir en euros et le ramener au litre — d'où la série euro/dollar.

**Sources de secours.** La FRED est protégée contre les robots et refuse
parfois l'accès à certaines adresses (constaté depuis un serveur de calcul en
décembre 2026). Plutôt que de laisser le modèle sans cours de marché, on se
rabat alors sur la source d'origine : les cotations pétrolières de la FRED
sont recopiées de l'EIA (l'agence américaine de l'énergie), qui publie les
mêmes chiffres en fichiers Excel ; le taux euro/dollar vient alors de la
Banque centrale européenne. Les valeurs du pétrole sont identiques ; le taux
de la BCE, fixé à 14 h 15 à Francfort et non à midi à New York, diffère au
plus de quelques dix-millièmes, sans effet mesurable sur le modèle.

**Le taux euro/dollar vient d'abord de la BCE.** Elle le publie chaque jour
ouvré vers 16 h, alors que la FRED ne le reprend qu'une fois par semaine, le
lundi soir : une collecte du vendredi n'y trouve que le taux du vendredi
précédent. La FRED ne sert plus, pour lui, que de secours.
"""
import csv
import datetime as dt
import io

import httpx

from carburants import config

# Quelle source a servi pour chaque série lors du dernier téléchargement,
# pour pouvoir le dire dans le journal de la collecte.
SOURCE_UTILISEE = {}


def _lire_csv_fred(texte, serie):
    """Lit le CSV de la FRED : une date, une valeur, « . » les jours chômés."""
    lecteur = csv.reader(io.StringIO(texte))
    entete = next(lecteur, [])
    if len(entete) < 2:
        raise ValueError(f"Format inattendu pour la série {serie} : {entete[:2]}")
    valeurs = []
    for ligne in lecteur:
        if len(ligne) < 2:
            continue
        date_texte, valeur_texte = ligne[0], ligne[1]
        if valeur_texte in (".", "", "NA"):
            continue
        try:
            valeurs.append((date_texte, float(valeur_texte)))
        except ValueError:
            continue
    return valeurs


def _lire_xls_eia(contenu):
    """Lit un fichier historique de l'EIA (format Excel 97, feuille « Data 1 »).

    Les trois premières lignes sont des titres ; viennent ensuite une date
    (au format numérique d'Excel) et une valeur par jour coté.
    """
    import xlrd  # importé ici : seule la voie de secours en a besoin

    classeur = xlrd.open_workbook(file_contents=contenu)
    feuille = classeur.sheet_by_name("Data 1")
    valeurs = []
    for i in range(3, feuille.nrows):
        date_excel, valeur = feuille.row_values(i)[:2]
        if not isinstance(date_excel, float) or not isinstance(valeur, float):
            continue
        jour = xlrd.xldate_as_datetime(date_excel, classeur.datemode).date()
        valeurs.append((jour.isoformat(), valeur))
    return valeurs


def _lire_csv_bce(texte):
    """Lit l'export CSV de la BCE : la date et la valeur ont chacune leur colonne."""
    lecteur = csv.DictReader(io.StringIO(texte))
    valeurs = []
    for ligne in lecteur:
        try:
            valeurs.append((ligne["TIME_PERIOD"], float(ligne["OBS_VALUE"])))
        except (KeyError, TypeError, ValueError):
            continue
    return valeurs


def _telecharger_secours(serie):
    """Même série, prise à la source d'origine quand la FRED refuse."""
    if serie in config.SECOURS_EIA:
        url = config.URL_EIA_XLS.format(fichier=config.SECOURS_EIA[serie])
        reponse = httpx.get(url, timeout=90.0, follow_redirects=True)
        reponse.raise_for_status()
        return "EIA", _lire_xls_eia(reponse.content)
    if serie == config.SERIE_EURUSD:
        reponse = httpx.get(config.URL_BCE_EURUSD, timeout=90.0, follow_redirects=True)
        reponse.raise_for_status()
        return "BCE", _lire_csv_bce(reponse.text)
    raise ValueError(f"Aucune source de secours pour la série {serie}")


def _telecharger_fred(serie):
    """La série telle que la publie la FRED."""
    reponse = httpx.get(config.URL_FRED_CSV.format(serie=serie),
                        timeout=60.0, follow_redirects=True)
    reponse.raise_for_status()
    return "FRED", _lire_csv_fred(reponse.text, serie)


def source_principale(serie):
    """La BCE pour le taux de change (quotidienne), la FRED pour le reste."""
    return "BCE" if serie == config.SERIE_EURUSD else "FRED"


def _telecharger_serie(serie):
    """Récupère une série et renvoie une liste de (date, valeur).

    La FRED écrit « . » pour les jours sans cotation (week-ends, jours fériés
    américains). Ces lignes sont ignorées plutôt que converties en zéro, ce qui
    créerait des chutes de prix imaginaires. Si la source principale refuse ou
    répond autre chose qu'une série, on passe à l'autre ; si celle-ci échoue
    aussi, c'est l'erreur de la source principale qui est remontée.
    """
    sources = [_telecharger_fred, _telecharger_secours]
    if source_principale(serie) != "FRED":
        sources.reverse()
    premiere_erreur = None
    for telecharger in sources:
        try:
            source, valeurs = telecharger(serie)
            if not valeurs:
                raise ValueError(f"Série {serie} vide")
        except Exception as erreur:
            premiere_erreur = premiere_erreur or erreur
            continue
        SOURCE_UTILISEE[serie] = source
        return valeurs
    raise premiere_erreur


def recuperer_brent(depuis=None):
    """Prix du baril de Brent en dollars, un point par jour ouvré."""
    valeurs = _telecharger_serie(config.SERIE_BRENT)
    if depuis:
        valeurs = [(d, v) for d, v in valeurs if d >= depuis]
    return [(d, "brent_usd", v) for d, v in valeurs]


def recuperer_eurusd(depuis=None):
    """Taux de change : nombre de dollars pour un euro."""
    valeurs = _telecharger_serie(config.SERIE_EURUSD)
    if depuis:
        valeurs = [(d, v) for d, v in valeurs if d >= depuis]
    return [(d, "eurusd", v) for d, v in valeurs]


def brent_en_euros_par_litre(brent_usd, taux_eurusd):
    """Convertit un baril en dollars vers un prix en euros par litre.

    C'est la « matière première » contenue dans un litre de carburant, hors
    raffinage, transport, marges et taxes. À titre de repère, quand le baril
    vaut 100 $ et l'euro 1,10 $, cela représente environ 0,57 € par litre —
    soit à peine un tiers du prix affiché à la pompe. Le reste est
    essentiellement constitué de taxes.
    """
    if not brent_usd or not taux_eurusd:
        return None
    return brent_usd / taux_eurusd / config.LITRES_PAR_BARIL


def recuperer_raffines(depuis=None):
    """Cotations des carburants déjà raffinés, en dollars par gallon.

    C'est ce qu'achète réellement une station : le brut ne se verse pas dans un
    réservoir. Ces prix ont leur propre dynamique — capacités de raffinage,
    saisonnalité, arbitrages entre continents — que le seul cours du baril ne
    traduit pas.
    """
    valeurs = []
    for serie in (config.SERIE_GAZOLE_RAFFINE, config.SERIE_ESSENCE_RAFFINEE):
        for date, valeur in _telecharger_serie(serie):
            if depuis and date < depuis:
                continue
            valeurs.append((date, serie, valeur))
    return valeurs


def rafraichir(depuis=None, journal=print):
    """Télécharge toutes les séries de marché et les enregistre en base."""
    from carburants import base

    lignes = (recuperer_brent(depuis) + recuperer_eurusd(depuis)
              + recuperer_raffines(depuis))
    base.enregistrer_marche(lignes)
    secours = sorted({f"{s} ← {src}" for s, src in SOURCE_UTILISEE.items()
                      if src != source_principale(s)})
    precision = f" (source habituelle indisponible, secours : {', '.join(secours)})" if secours else ""
    journal(f"  marché : {len(lignes)} valeurs enregistrées{precision}")
    return len(lignes)
