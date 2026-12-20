"""Reconstitue le palmarès du modèle sur les mois écoulés.

Le détail de la méthode, et la règle qui la gouverne (ne jamais employer une
donnée postérieure à la date simulée), sont dans carburants/modele/palmares.py.
Les jours qui ont déjà une prévision ne sont pas touchés : on peut relancer ce
script sans rien abîmer.

    python scripts/reconstituer_palmares.py --mois 18
"""
import argparse
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore")

from carburants import base
from carburants.modele import palmares


def main():
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--mois", type=int, default=palmares.MOIS_PAR_DEFAUT,
                           help="nombre de mois à reconstituer")
    options = analyseur.parse_args()

    base.initialiser()
    print(f"Reconstitution du palmarès sur {options.mois} mois")
    print("=" * 70)
    total = palmares.reconstituer_tout(options.mois, print)
    bilan = base.palmares()
    print("=" * 70)
    print(f"  {total} prévisions reconstituées")
    print(f"  {bilan['nb_jugees']} jugées → {bilan['taux_reussite']} % de bon sens")


if __name__ == "__main__":
    main()
