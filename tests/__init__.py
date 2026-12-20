"""Tests automatiques du projet.

Lancement, depuis la racine du dépôt :

    python -m unittest discover -s tests -t .

**Sécurité des données.** Le dossier des données est redirigé vers un dossier
temporaire *avant* que le moindre module de l'application soit importé : le
chemin de la base est fixé une fois pour toutes à l'import de
carburants/config.py, et un test lancé trop tard écrirait dans la vraie base.
Chaque fichier de tests vérifie en outre, avant de commencer, que cette
redirection a bien pris effet.
"""
import os
import tempfile

DOSSIER_ESSAI = tempfile.mkdtemp(prefix="carburants-essais-")
os.environ["DOSSIER_DONNEES"] = DOSSIER_ESSAI


def verifier_isolement():
    """Refuse de continuer si la base utilisée n'est pas celle des essais."""
    from carburants import config

    if not str(config.BASE_SQLITE).startswith(DOSSIER_ESSAI):
        raise RuntimeError(
            f"Les tests visent {config.BASE_SQLITE} au lieu du dossier d'essai : arrêt."
        )
