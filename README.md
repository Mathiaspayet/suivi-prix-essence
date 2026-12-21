# Suivi du prix des carburants

Une petite application web, à héberger chez soi, qui répond à une question
précise : **faut-il faire le plein maintenant, ou attendre ?**

Elle fait six choses :

- **comparer** les stations autour d'une commune, sur une carte ou en liste,
  triées par prix ou par distance, avec leur enseigne ;
- **montrer ce qui vient de bouger** — baril, moyenne nationale et stations
  voisines, sur 24 heures et sur 7 jours, côte à côte ;
- **suivre** l'évolution du prix et la comparer au cours du pétrole brut ;
- **prévoir** le sens de la prochaine variation, et prévenir par courriel quand il change ;
- **comparer des stations précises** en cochant leur courbe dans la liste ;
- **préparer un trajet** : où s'arrêter, et combien mettre, pour payer le
  moins possible sans faire de détour (voir plus bas).

---

## Ce que vaut la prévision, sans enjoliver

Ce point mérite d'être lu avant tout le reste, car il détermine la confiance à
accorder à l'outil.

**Le prix exact est imprévisible.** La première version de ce projet cherchait à
répondre à « combien vaudra le gazole dans quinze jours ». Elle y répondait
moins bien que la phrase « la même chose qu'aujourd'hui » — de 12 à 44 % moins
bien selon les cas. Ce n'est pas un défaut de réglage : le niveau futur d'un
prix de carburant est une marche aléatoire, et aucun algorithme n'y peut rien.

**Le sens de la variation, lui, se devine en partie.** Les stations répercutent
leurs hausses par paliers sur plusieurs jours, si bien qu'une tendance entamée a
de bonnes chances de se poursuivre. C'est ce que l'outil exploite, et c'est
aussi tout ce dont on a besoin pour décider de faire le plein ou non.

**Ce n'est pas l'algorithme le plus savant qui gagne.** Trois familles ont
concouru, et le classement est instructif. Les *arbres de gradient*, les plus
sophistiqués, arrivent derniers : chaque arbre corrigeant les erreurs du
précédent, ils finissent par apprendre le bruit par cœur. La *régression
logistique* fait honorablement, sa simplicité même l'empêchant de s'égarer. Et
c'est la *forêt aléatoire* qui l'emporte de trois à cinq points — cinq cents
arbres indépendants dont on moyenne les avis, si bien que leurs erreurs se
compensent au lieu de s'accumuler.

Une version antérieure de ce projet concluait que « les arbres sont mauvais
ici ». C'était faux, et l'erreur vaut d'être signalée : un seul essai avait été
fait, avec le gradient. La manière dont les arbres sont assemblés compte
davantage que le fait d'en employer.

Justesse **constatée** sur les prévisions arrivées à échéance de janvier 2025
à décembre 2026, rejouées jour par jour avec les seules informations dont
l'outil disposait à chaque date (8 071 prévisions jugées ; voir plus bas
pourquoi ce tableau a été refait en décembre 2026) :

| Carburant | à 7 jours | à 14 jours | à 30 jours |
|-----------|-----------|------------|------------|
| Gazole    | 76 %      | 63 %       | 56 % ✗ |
| SP95      | **80 %**  | 67 %       | 57 % ✗ |
| SP98      | 78 %      | 65 %       | 57 % ✗ |
| E10       | 76 %      | 62 %       | 57 % ✗ |
| E85       | 81 %      | 87 %       | 70 % |
| GPLc      | 100 %*    | 86 %       | 81 % |

\* Sur 74 prévisions seulement : le GPLc bouge rarement d'un demi-centime en
une semaine, et seules ces semaines-là sont jugées.

Les cases marquées ✗ tombent sous les 60 % : **l'application refuse d'y donner
un avis** et l'affiche comme « non communiqué ». Annoncer une tendance qu'on
sait fausse une fois sur deux rendrait un service douteux.

**Ces chiffres sont plus bas que ceux de la validation**, et l'écart mérite
d'être expliqué. La validation découpe l'historique en six périodes successives
et moyenne les résultats — mais certaines périodes anciennes, comme la flambée
de 2022, étaient bien plus faciles à prévoir que le marché actuel. Sur le gazole
à trente jours, la moyenne des six annonce 62 % là où le palmarès des deux
dernières années en donne 56. Ce qui intéresse celui qui consulte la page n'est pas la moyenne
des six dernières années, mais si l'outil voit juste **en ce moment**. C'est
donc le palmarès réel qui s'affiche dès qu'il compte plus de cent prévisions
jugées.

Autrement dit : **à sept jours, l'outil se trompe environ une fois sur quatre
ou cinq.** À quatorze, une fois sur trois. À trente, il se tait.

Encore ces erreurs ne se répartissent-elles pas régulièrement : elles arrivent
par séries de plusieurs jours. Un second modèle apprend à reconnaître ces
périodes et l'application y relève son exigence avant de se prononcer, en
l'affichant (« ⚠ Période instable »). Le détail est plus bas, mais le principe
tient en une phrase : **l'outil sait à peu près quand il ne sait pas.**

### Décembre 2026 : la mesure trichait, sans le vouloir

En cherchant à améliorer la prévision, on a d'abord vérifié qu'elle était bien
mesurée. Elle ne l'était pas.

Les cours du pétrole qu'emploie le modèle (Brent, gazole et essence de gros)
viennent de l'EIA, l'agence américaine de l'énergie, qui ne les publie **qu'une
fois par semaine** : le mercredi en fin d'après-midi, jusqu'au mardi. La FRED,
qui les reprend, ne fait pas mieux, et son taux euro/dollar n'est mis à jour
que le lundi soir. Le matin d'une collecte, les cours les plus récents ont donc
de deux à dix jours.

Or le modèle apprenait — et la validation le jugeait — avec les cours **du jour
même**. Il s'habituait à une information qu'il n'aurait jamais en service.
Rejoué jour par jour avec ce qu'on savait vraiment à chaque date (vingt-cinq
périodes glissantes, 2022-2026) :

| À 7 jours | Annoncé | Réellement obtenu | Règle « la tendance continue » |
|-----------|---------|-------------------|--------------------------------|
| Gazole    | 76 %    | 65 %              | 72 % |
| SP95      | 84 %    | 73 %              | 76 % |
| SP98      | 82 %    | 69 %              | 73 % |
| E10       | 79 %    | 64 %              | 70 % |

Dans les douze cas étudiés (quatre carburants, trois horizons), l'outil réel
faisait **moins bien que la simple règle de tendance**. Le palmarès reconstitué
sur les mois passés souffrait du même défaut, puisqu'il rejouait le modèle avec
les mêmes cours.

**Quatre corrections**, toutes en place :

1. Chaque cotation est vue **telle qu'elle était publiée** le matin du calcul —
   à l'apprentissage, à la validation, au palmarès comme à la prévision du
   jour (`modele/caracteristiques.py`). Le modèle apprend enfin dans les
   conditions où il sert.
2. Le taux euro/dollar vient désormais de la **Banque centrale européenne**,
   qui le publie chaque jour ouvré, et non plus de la FRED.
3. La journée en cours n'est plus employée : au moment de la collecte,
   l'archive n'en contient presque rien, et sa « moyenne » n'était que celle de
   la veille recopiée.
4. Une donnée **fraîche** a été ajoutée : la **diffusion** des mouvements entre
   stations. Chaque jour, on compte combien de stations ont monté ou baissé
   leur prix la veille, et sur sept jours. Une hausse du marché gagne le pays
   en une à deux semaines, enseigne après enseigne : la part des stations qui
   ont déjà bougé dit où en est le mouvement, et ce qui reste à venir pour les
   autres. Elle se lit dans les prix de la veille, sans attendre aucune
   publication.

Sur les mêmes vingt-cinq périodes, cette diffusion fait gagner **de quatre à
sept points à sept jours** par rapport à la règle de tendance, et l'emporte
dans seize à vingt périodes sur vingt-cinq : un gain régulier, pas un coup de
chance. À quatorze jours, le gain est plus mince (de −0,5 à +4 points). À
trente jours, rien ne bat la règle de tendance.

Justesse mesurée par l'application elle-même, sur des périodes que le modèle
n'avait jamais vues, avec les cours tels que publiés (2019-2026, six
périodes) :

| Carburant | à 7 jours | à 14 jours | à 30 jours |
|-----------|-----------|------------|------------|
| Gazole    | **77 %** (tendance 74) | 69 % (67) | 62 % (61) |
| SP95      | **83 %** (77) | 73 % (71) | 60 % — tendance |
| SP98      | **81 %** (76) | 71 % (69) | 60 % — tendance |
| E10       | **77 %** (72) | 69 % (67) | 60 % — tendance |
| E85       | 77 % (76) | 82 % — tendance | 71 % — tendance |
| GPLc      | **87 %** (79) | 78 % — tendance | 72 % — tendance |

*Entre parenthèses, la règle de tendance. « — tendance » : c'est elle que
l'application retient, parce qu'elle fait au moins aussi bien que les modèles.*

Ces chiffres ressemblent à ceux qu'annonçait l'ancienne version. La différence
est qu'ils sont, cette fois, ceux que l'outil obtient en service.

**Est-ce le mieux qu'on puisse faire ?** Avec des données gratuites,
probablement, à peu de chose près. L'expérience a aussi mesuré ce
qu'apporterait un cours du pétrole **quotidien** (celui de la veille) : environ
cinq points de plus sans la diffusion, presque rien avec elle — les deux disent
la même chose. Et aucune source quotidienne gratuite n'est exploitable : Stooq
exige désormais un calcul anti-robot, Yahoo refuse les requêtes automatiques,
la FRED et l'EIA sont hebdomadaires. Au-delà, il faudrait s'abonner à des
cotations professionnelles, pour un gain incertain.

Au premier démarrage de cette version, l'application relit les archives
annuelles pour calculer la diffusion (une à deux minutes par année),
réentraîne et revalide tous les modèles, puis **refait le palmarès
reconstitué** avec les cours tels que publiés. Comptez de trente minutes à une
heure sur un petit NAS ; la page reste consultable pendant ce temps. Les
prévisions réellement rendues jour après jour ne sont jamais touchées.

### Ce n'est pas le baril qu'il faut regarder

Une station n'achète pas de pétrole brut : elle achète du gazole ou de
l'essence **déjà raffinés**, dont le prix de gros a sa propre dynamique —
capacités de raffinage, saisonnalité, arbitrages entre continents. Le baril
n'en est qu'une composante.

Substituer ces cotations de gros au seul cours du brut fait gagner deux à
quatre points de justesse sur les essences : le SP95 à sept jours passe de
78 à 82 %. C'est le gain le plus net obtenu sur ce projet, et il ne vient pas
d'un algorithme plus savant mais d'une donnée mieux choisie.

Un indice de peur des marchés (l'OVX, volatilité du pétrole) a été testé dans
la foulée : il n'apporte rien du tout — corrélation de 0,03 avec les
variations à venir — et dégrade même légèrement les résultats. Il a donc été
écarté.

### Pourquoi deux méthodes selon les carburants

Le modèle statistique n'est pas retenu partout. Sur l'E85 et le GPLc, il se
faisait battre de dix à vingt-cinq points par une simple règle de tendance. La
raison est limpide : ces carburants ne suivent pas le pétrole. L'E85 est de
l'éthanol, dont le prix dépend de la betterave et de la canne à sucre ; le GPLc
est du propane, négocié sur un autre marché. Les variables construites autour
du baril de Brent n'y apportent rien et égarent le modèle.

La diffusion entre stations, elle, ne doit rien au pétrole : depuis son
arrivée, le modèle reprend l'avantage à sept jours sur ces deux carburants
(87 % contre 79 % sur le GPLc). Au-delà, la règle de tendance reste devant.

Le programme mesure les deux méthodes à chaque entraînement et conserve celle
qui a réellement gagné, carburant par carburant et horizon par horizon. La page
d'accueil indique toujours laquelle a été employée.

### Ce que dit la recherche, et ce qu'elle a donné ici

La littérature sur la prévision du pétrole converge sur un point décourageant :
**la marche aléatoire est très difficile à battre** à court horizon. Alquist,
Kilian et Vigfusson montrent qu'un modèle nourri des stocks mondiaux et de
l'activité économique y parvient, mais à l'échelle mensuelle et sur des
horizons allant jusqu'à neuf mois ; les travaux récents d'Ellwanger et Snudden
vont plus loin et doutent qu'un modèle quelconque batte durablement le prix de
fin de mois. Les contrats à terme n'aident qu'au-delà d'un an.

Cela oriente la recherche ailleurs : non pas prévoir le baril, mais **mieux
modéliser sa répercussion à la pompe**. C'est le domaine des modèles à
correction d'erreur asymétrique issus de Borenstein, Cameron et Gilbert, avec
leur raffinement le plus intéressant — une *bande d'inaction*, en deçà de
laquelle les stations ne changent pas leurs étiquettes, et dont le seuil
diffère selon le sens du mouvement.

Trois familles de variables ont été construites et mesurées sur cette base :
correction d'erreur asymétrique avec bande d'inaction, indicateurs d'analyse
technique (force relative, MACD, bandes de Bollinger, croisements de moyennes),
et effets de calendrier.

**Aucune n'apporte de gain durable.** Une première mesure sur six périodes
annonçait +1,25 point ; reprise sur vingt-cinq fenêtres glissantes, elle tombe
à +0,2 point, et la part des fenêtres où le jeu enrichi l'emporte oscille
autour de cinquante pour cent — un tirage à pile ou face. L'explication est
probablement que la forêt aléatoire voyait déjà cette information : la
correction d'erreur et la force relative ne sont que des transformations non
linéaires du même historique de prix, qu'un ensemble d'arbres approche seul.

### En revanche, les pourcentages affichés mentaient

Cette recherche a révélé un défaut plus grave que l'absence de gain, et qui
n'avait jamais été vérifié : **la confiance annoncée ne correspondait pas à la
réussite constatée.**

Mesuré sur les prévisions déjà jugées, à trente jours :

| Confiance annoncée | Réussite réelle | Écart |
|--------------------|-----------------|-------|
| 90-100 %           | 60,0 %          | −34,2 |
| 80-89 %            | 63,3 %          | −20,8 |
| 70-79 %            | 56,0 %          | −18,3 |

Annoncer « 90 % de probabilité » pour réussir six fois sur dix n'est pas une
imprécision, c'est une promesse non tenue. La décomposition par méthode
désignait le coupable principal : la régression logistique sur l'E10 à trente
jours, qui annonçait 75,5 % pour 48,8 % de réussite.

Un correcteur de confiance est désormais ajusté pour chaque carburant et chaque
horizon, sur les probabilités rendues pendant la validation — donc sur des
jours jamais appris. Trois candidats concourent, dont l'absence de correction,
et le meilleur est retenu sur une moitié d'observations que l'ajustement n'a
pas vue.

| Horizon | Écart avant | Écart après |
|---------|-------------|-------------|
| 7 jours | 6,8 points  | **3,6** |
| 14 jours| 4,6 points  | 4,5 |
| 30 jours| 16,8 points | **4,1** |

La justesse y gagne accessoirement deux points — le correcteur fait basculer du
bon côté des prévisions qui hésitaient. Le palmarès affiche désormais la
confiance annoncée en regard de la réussite constatée : les deux colonnes
doivent rester proches, et c'est vérifiable d'un coup d'œil.

### Un modèle plus puissant ferait-il mieux ?

La question mérite d'être posée franchement, et elle a été traitée comme les
autres : en mesurant. Deux familles bien plus lourdes que la forêt aléatoire
ont concouru sur les mêmes données, avec la même validation.

*Ces comparaisons datent d'avant la correction de décembre 2026 : leurs
niveaux sont surestimés (cours du jour même). Le classement, lui, tient :
toutes les méthodes profitaient du même biais.*

**Réseaux de neurones.** Un réseau dense et un réseau récurrent (LSTM), les
deux architectures que la littérature applique aux séries de prix.

| Cas | Forêt | Dense | LSTM |
|-----|-------|-------|------|
| Gazole 7 j | **77,2 %** | 74,3 % | 70,8 % |
| Gazole 30 j | **63,9 %** | 54,4 % | 60,6 % |
| SP95 7 j | **84,3 %** | 83,1 % | 78,7 % |
| SP95 30 j | **63,8 %** | 56,5 % | 56,4 % |
| E10 7 j | **78,9 %** | 75,9 % | 72,1 % |
| E10 30 j | **61,0 %** | 55,7 % | 54,3 % |

La forêt gagne les six cas, souvent largement. Ce n'est pas une surprise : un
réseau de neurones réclame des dizaines de milliers d'exemples pour donner sa
mesure. Il y en a ici deux mille cinq cents, et vingt variables.

**Modèle de fondation.** Chronos-Bolt, pré-entraîné par Amazon sur des
milliards de points de séries temporelles, appliqué tel quel — sans le moindre
apprentissage sur les données de ce projet.

| Cas | Chronos | « rien ne change » | Forêt |
|-----|---------|--------------------|-------|
| Gazole 7 j | 73,5 % | 73,5 % | **79,4 %** |
| Gazole 30 j | 59,5 % | 51,4 % | **62,2 %** |
| SP95 7 j | 64,5 % | 67,7 % | **71,0 %** |
| SP95 30 j | 54,5 % | **57,6 %** | 51,5 % |

Il ne bat la forêt nulle part, et ne bat le naïf qu'une fois sur deux. La
raison est structurelle plutôt que technique : Chronos ne voit que la série des
prix à la pompe. Il ignore la cotation de gros — c'est-à-dire précisément
l'information qui a apporté le gain le plus net de ce projet.

Autrement dit, **la taille du modèle n'est pas ce qui limite.** Ce qui limite,
c'est la quantité d'information disponible, et elle est modeste : sept ans de
prix quotidiens et une poignée de cotations. Aucune architecture n'invente une
information absente des données.

### Les erreurs n'arrivent pas au hasard, et cela se voit venir

Une observation a ouvert la seule piste qui ait abouti. En comptant les erreurs
du modèle jour après jour, on trouve des **séries de quinze jours consécutifs
faux**, là où l'indépendance en prédirait quatre. Cinq épisodes de ce genre
concentrent 36 % de toutes les erreurs.

L'hypothèse d'une cause fiscale — les hausses de taxes de janvier — a été
testée puis rejetée : janvier est au contraire le mois le plus facile (13,7 %
d'erreurs), le pire étant mai (35,4 %).

Il existe donc des périodes où le modèle est durablement à côté. Reste à les
reconnaître à l'avance, et c'est le rôle d'un **second modèle entraîné non pas
sur les prix, mais sur les erreurs du premier** — à partir des mêmes variables,
toutes connues au moment de prévoir.

Contrôlé comme le reste, en le réajustant à chaque fenêtre et en le jugeant sur
la suivante, comme il le serait en service. Voici ce que le programme lui-même
a mesuré et décidé au dernier entraînement (décembre 2026, cours tels que
publiés) :

| Cas | Écart médian | Fenêtres réussies | Verdict |
|-----|--------------|-------------------|---------|
| SP95 7 j | **+17,7 pt** | 67 % | **retenu** |
| SP98 14 j | **+16,7 pt** | 77 % | **retenu** |
| Gazole 30 j | **+16,7 pt** | 67 % | **retenu** |
| SP95 14 j | **+10,0 pt** | 67 % | **retenu** |
| E10 7 j | **+10,0 pt** | 73 % | **retenu** |
| E10 14 j | **+10,0 pt** | 69 % | **retenu** |
| SP98 7 j | +13,3 pt | 60 % | écarté — irrégulier |
| Gazole 7 j | +5,0 pt | 50 % | écarté |
| Gazole 14 j | −8,3 pt | 43 % | écarté |

Les trois cas à trente jours des essences n'y figurent pas : la règle de
tendance y est retenue, et elle n'a pas d'erreurs à donner à apprendre.

*L'écart est le taux d'erreur des jours signalés risqués moins celui des jours
jugés sûrs. Un signal utilisable demande un écart franc **et** régulier : au
moins 8 points, et deux fenêtres sur trois réussies. Les deux conditions
comptent — le gazole à trente jours affiche un écart de 17 points, mais une
fenêtre sur deux seulement, ce qui ne vaut guère mieux qu'un tirage au sort.*

Sur le SP98 à quatorze jours, les jours signalés se trompent dix-sept points
plus souvent que les autres, et le signal tient sur trois fenêtres sur quatre.
Six cas franchissent la barre ; les autres sont écartés, exactement comme une
méthode battue en validation. La liste change d'un entraînement à l'autre :
c'est le programme qui décide, chaque mois, sur pièces.

Ce veilleur ne rend pas la prévision meilleure. Il la rend plus prudente quand
il le faut : les jours signalés, l'outil n'ose une recommandation qu'au-delà de
72 % de probabilité au lieu de 62 %, et la page l'annonce en clair
(« ⚠ Période instable »). **Savoir quand se taire** est le seul progrès que
cette campagne de mesures ait produit — et il ne doit rien à un modèle plus
gros.

### Pistes explorées et écartées

Consignées ici pour éviter de refaire le trajet. Toutes ont été mesurées, pas
supposées.

| Piste | Résultat |
|-------|----------|
| Prévoir le prix exact | 12 à 44 % **moins bien** que « le même prix qu'aujourd'hui » |
| Cours du pétrole de la veille (source quotidienne) | +5 points sans la diffusion, presque rien avec ; aucune source gratuite exploitable |
| Moyenne forêt + régression logistique | −3 à −8 points face à la forêt seule |
| Arbres de gradient | derniers des trois familles testées |
| Indice de peur du pétrole (OVX) | corrélation 0,03 avec l'avenir ; dégrade le modèle |
| Marge de raffinage | n'ajoute rien aux cotations de gros dont elle dérive |
| Indice base 100 pour le graphique | amplitudes trop inégales, les courbes ne se superposent pas |
| **Entraîner sur les 13 régions** | **neutre à 7 jours, −7 points à 14 jours** |
| Dispersion entre régions comme signal | neutre (±0,3 point) |
| Correction d'erreur asymétrique, bande d'inaction | +0,2 point sur 25 fenêtres |
| Analyse technique (RSI, MACD, Bollinger) | +0,2 point, gagne une fenêtre sur deux |
| **Réseaux de neurones (dense, LSTM)** | **perd les 6 cas face à la forêt** |
| **Modèle de fondation Chronos-Bolt** | **ne bat ni la forêt, ni « rien ne change »** |
| Cause fiscale des erreurs groupées | janvier est le mois le plus **facile** |
| Effets de calendrier | −0,1 point |
| Tensions de raffinage | −1,1 point |
| **Une enseigne qui baisse en premier** | **artefact : avance réelle de 0 jour** |

La piste régionale méritait d'être tentée : treize séries de 2 800 jours, c'est
soixante-treize fois plus de lignes d'entraînement. Elle échoue pour une raison
qui saute aux yeux une fois mesurée — les régions corrèlent à **0,99** avec la
moyenne nationale et bougent le **même jour** qu'elle. Ce ne sont pas treize
informations, mais treize copies. Le modèle s'y dilue en apprenant une « région
moyenne » qui ne correspond à aucune.

Quant aux niveaux de prix, ils diffèrent bien d'une région à l'autre, mais de
5 centimes entre les extrêmes — là où les stations d'un même bassin de vie
s'étalent couramment sur 25 centimes. Le comparateur de stations répond déjà à
cette question, et bien mieux.

---

## Les enseignes : ce qu'on en a appris, et pourquoi le tableau a disparu

Le fichier officiel des prix ne publie pas l'enseigne : quarante-sept champs,
aucun ne la porte. Elle est reconstituée à partir d'un référentiel
communautaire publié sur data.gouv.fr, enrichi par OpenStreetMap, qui couvre
98 % des stations en service. **Cette reconstitution reste en place** : c'est
elle qui met « Carrefour » ou « E.Leclerc » en face de chaque ligne de la liste
des stations.

Ce qui a disparu, c'est le **classement national des enseignes** qui occupait
une section entière de la page. Il répondait à une question mal posée. Savoir
qu'un réseau est en moyenne le moins cher de France ne sert à rien si l'on n'en
a aucun exemplaire à vingt kilomètres — et si l'on en a un, la liste des
stations voisines le dit déjà, avec son prix réel plutôt qu'une médiane
nationale. Les mesures ci-dessous, elles, gardent leur intérêt : elles
expliquent ce qu'on observe dans cette liste.

Les stations d'autoroute étaient systématiquement écartées de ces comparaisons.
Elles se vendent nettement plus cher, et les réseaux n'en comportent pas la
même proportion : Shell en compte sept sur dix, les supermarchés aucune. Les
inclure imputerait à la politique commerciale d'une enseigne ce qui ne tient
qu'à l'emplacement de ses stations — l'écart apparent entre la moins chère et
la plus chère tombe de 41 à 30 centimes une fois l'autoroute retirée.

### Des marges très inégales

Trente centimes par litre séparent le réseau le moins cher du plus cher, soit
quinze euros sur un plein de cinquante litres.

Cet écart se lit directement comme un écart de marge, et c'est ce qui rend la
comparaison solide : les taxes sont identiques pour toutes les enseignes sur un
même carburant, et le carburant de gros s'achète à peu près au même prix. Tout
ce qui diffère est donc la marge — sans qu'il soit besoin de connaître le
montant des taxes, qui s'annule dans la soustraction. Sur trente centimes
d'écart à la pompe, vingt-cinq reviennent au distributeur ; le reste part en
TVA, qui frappe aussi la marge.

### Aucune enseigne ne baisse en premier

Question naturelle : un réseau annonce-t-il les baisses avant les autres ? Une
première mesure semblait le confirmer — E.Leclerc paraissait devancer le marché
de onze jours sur trente épisodes de baisse depuis 2019.

**C'était un artefact.** La méthode cherchait le premier jour où une enseigne
fléchissait de plus d'un centime : une enseigne qui ajuste souvent franchit
naturellement ce seuil avant une enseigne inerte, sans rien anticiper du tout.
Or E.Leclerc est justement la plus réactive du panel — 0,61 centime de
variation quotidienne contre 0,30 pour la plus lente, et 22 % de jours en
baisse contre 10 %.

Reprise avec une mesure insensible au bruit — la date du point bas de chaque
épisode, qui ne dépend d'aucun seuil — l'avance médiane de **toutes** les
enseignes tombe à zéro jour. Elles bougent ensemble.

C'est la conclusion pratique à retenir : **il n'y a pas d'enseigne à guetter**.
Il y a des stations plus ou moins chères, et la liste les donne. La réactivité
d'un réseau ne mesure que la fréquence de ses ajustements, à la hausse comme à
la baisse, et non une capacité d'anticipation.

---

## Lire la page

### « Ce qui a bougé récemment »

Trois tuiles côte à côte, et c'est leur juxtaposition qui compte : le **baril**,
la **moyenne française à la pompe**, et les **stations autour de chez soi**,
chacune sur deux échéances.

| | Ce qu'on y lit |
|---|---|
| Pétrole brut | dernière séance et 7 jours, en pourcentage |
| Le carburant choisi à la pompe | 24 heures et 7 jours, en centimes par litre |
| Les stations du voisinage | médiane des variations de ces stations |

L'écart entre la première tuile et les deux autres est l'information utile :
quand le baril prend 12 % en une semaine et la pompe 1,7 %, la hausse n'est pas
finie. Une phrase sous les tuiles énonce cette lecture, avec les deux nombres
qui la fondent.

Deux honnêtetés de vocabulaire. Pour le baril on écrit « dernière séance » et
non « 24 heures » : les marchés ne cotent ni le week-end ni les jours fériés,
et la donnée publique accuse quelques jours de retard — affichés sous la tuile.
Pour une station dont l'historique ne remonte pas assez loin, on écrit « — »
plutôt que zéro : un prix inconnu n'est pas un prix stable.

### La liste des stations

Elle se trie **par prix** ou **par distance**, et le tri intervient avant la
troncature de la liste : trier par distance ne montre pas les plus proches
parmi les moins chères, mais bien les plus proches. Trois centimes ne valent
pas vingt kilomètres de détour, et l'outil n'a pas à trancher à la place de
celui qui conduit.

La station la moins chère reste en gras où qu'elle se trouve dans la liste.

L'adresse ne figure plus dans le tableau — enseigne et commune suffisent à
reconnaître une station — mais elle reste dans l'infobulle de la carte, qui est
la vue de détail qu'on ouvre exprès, et c'est bien là qu'on a besoin de savoir
où aller.

---

## Préparer un trajet : où s'arrêter, et combien mettre

Le bouton **« Préparer un trajet »**, en haut de la page, ouvre une seconde
page (`/trajet`). On y indique le départ et la destination, ce qu'il y a dans
le réservoir, et si l'on fait l'aller-retour (avec, au besoin, les kilomètres
roulés sur place). L'outil répond en une phrase — par exemple « Inutile de
passer à la pompe avant de partir ; au km 118, faites le plein chez
TotalEnergies Access de Tresses (1,799 €). Vous économisez 2,98 € par rapport
à votre habitude (plein avant de partir) » — puis détaille :

- **les options**, en cartes à comparer d'un coup d'œil — votre habitude, le
  plan conseillé, puis les autres de la plus rapide à la plus économique :
  pour chacune, l'**économie** par rapport à votre
  habitude, le **nombre d'arrêts** et le **détour en kilomètres et en
  minutes**. Exemple réel, Mimizan → Paris avec 24 L au départ :

  | Option | Économie | Arrêts | Détour |
  |---|---|---|---|
  | Votre habitude : plein avant de partir | référence | 1 | 2,2 km, 5 min |
  | **Conseillé** (Tresses) | **2,98 €** | 1 | 1,9 km, 6 min |
  | Le plus rapide (Gradignan) | −4,82 € (coûte plus) | 1 | ≈ 0,5 km, 1 min |
  | Le plus économique (une autre station de Gradignan) | 4,10 € | 1 | 3,5 km, 11 min |

  Toucher une option l'affiche en détail ;
- les **arrêts** de l'option choisie, avec la quantité à mettre et le prix payé.
  **Toucher un arrêt** affiche le chemin de la station : où quitter votre route
  (« au km 27, quittez votre route : continuez sur la D626 »), les consignes
  pour y aller et pour repartir, où vous retrouvez la route, et le détour
  mesuré. Le chemin est tracé sur la carte, qui s'y centre ;
- une **carte** du trajet, chaque station du chemin marquée de son prix (la
  molette de la souris zoome quand le pointeur est sur la carte) ;
- le **niveau du réservoir** kilomètre par kilomètre, réserve comprise.

### Ce qu'il calcule, et comment

1. **L'itinéraire** vient du service gratuit de l'IGN (Géoplateforme), comme
   la recherche des communes et adresses. Chaque tronçon est classé « voie
   rapide » au-delà de 95 km/h de moyenne, ce qui permet d'appliquer la bonne
   consommation : votre voiture consomme davantage sur autoroute.
2. **Les stations du chemin** sont celles qui se trouvent à moins de quelques
   kilomètres du tracé (5 km par défaut). Une station d'aire d'autoroute n'est
   retenue que si elle est **de votre côté** : on ne traverse pas une
   autoroute. Au retour, les côtés s'inversent.
3. **Le détour** de chaque station est d'abord estimé, puis, pour les stations
   que le plan retient, **mesuré pour de bon** : entre deux points du trajet
   qui encadrent la station, on compare le chemin qui passe par elle au chemin
   direct (`carburants/trajet/acces.py`). Là où les deux tracés se séparent,
   on quitte sa route ; là où ils se rejoignent, on la retrouve. Si le chemin
   de la station quitte la route dès le premier point (ou ne la retrouve qu'au
   second), la portion mesurée était trop courte : elle est doublée, deux fois
   au plus. La station est placée à son **adresse** quand ses coordonnées
   officielles sont arrondies au millième de degré (une centaine de mètres,
   plus de la moitié des stations) : les adresses de toutes les stations du
   trajet sont cherchées en un seul appel, pendant le téléchargement des prix.
   Une station qui borde une voie rapide sans être sur une aire, et que son
   adresse n'a pas permis de situer, est rattachée à la **route ordinaire** la
   plus proche : on ne la rejoint pas depuis l'autoroute. Exemple : la station
   de Labouheyre, au bord de l'A63, paraissait sans détour (rattachée à
   l'autoroute) ; mesurée depuis sa rue, son détour est de 1,7 km et 4 min.
   Le plan est recalculé tant qu'une
   mesure change la donne (quarante mesures au plus, le plan conseillé
   d'abord). Un détour resté estimé est marqué « ≈ ».
4. **Les prix** sont ceux du jour, demandés en direct au fichier officiel ; une
   station en rupture, ou dont le prix n'a pas été mis à jour depuis un mois,
   est écartée.
5. **L'optimisation** essaie toutes les façons de faire — où s'arrêter, et
   combien mettre, au dixième de litre près — et garde la moins chère. Elle
   compte le carburant brûlé pendant le détour, **le temps perdu** (2 € par
   arrêt et 15 € de l'heure, réglables) et la **valeur de ce qui reste** dans le
   réservoir à l'arrivée, au prix de la station la moins chère à moins de 10 km :
   partir avec moins d'essence n'est une économie que si on la rachète moins
   cher ailleurs.
6. **La réserve** n'est jamais entamée, ni en route ni à l'arrivée.
7. **Les options** viennent du même calcul, refait en comptant le temps
   autrement : de 0,50 € l'arrêt et 4 € de l'heure (chaque centime compte) à
   40 € l'arrêt et 300 € de l'heure (on est pressé). Le temps d'une option,
   ce sont ses minutes de détour plus cinq minutes par arrêt. Une option qui
   prend plus de temps n'est montrée que si elle rapporte au moins 30 centimes
   de plus qu'une option plus rapide ; quatre au plus.
8. **Votre habitude** sert de référence : le plein à la station la moins chère
   des cinq premiers kilomètres, puis le plein sur la route quand la jauge
   passe sous le quart, sauf si l'on peut finir le trajet sans entamer la
   réserve. Sans station près du départ, c'est le plein au fil de la route
   quand la jauge passe sous le quart. **L'économie compte ce qui reste dans
   le réservoir à l'arrivée**, au prix où l'on referait le plein sur place :
   payer moins à la pompe mais arriver plus vide n'est pas une économie.
9. **Tous les plans sont recomptés au litre près**, avec la même comptabilité
   (un plein se paie au centilitre près ; le calcul optimal, lui, travaille au
   dixième de litre). Le **plan conseillé** est alors celui qui coûte le moins
   selon vos réglages, argent et temps confondus — ce peut être votre habitude
   elle-même : la page le dit (« C'est exactement votre habitude »). Sans
   habitude possible, les économies sont comptées par rapport au plan
   conseillé.

C'est ce qui permet de répondre à des questions comme « faut-il faire le plein
avant de partir, ou plutôt sur place ? » ou « vaut-il mieux mettre vingt litres
ici et finir le plein là-bas ? » sans les poser une à une.

### À régler une fois : « Ma voiture et mes préférences »

Dans la page, une section dépliable rassemble la capacité du réservoir (60 L
par défaut), la réserve à ne pas entamer (8 L), les consommations sur route et
sur voie rapide (5,8 et 6,8 L/100 km), le coût d'un arrêt, la valeur d'une
heure et le détour maximal accepté. **Vérifiez la capacité du réservoir** : elle
change tout au calcul des pleins. Le bouton « Enregistrer » les garde pour les
fois suivantes.

### Limites

- Les prix sont ceux d'aujourd'hui : pour un retour lointain, ils auront pu
  bouger d'ici là.
- La page a besoin du service de l'IGN ; s'il ne répond pas, elle le dit.
- France métropolitaine uniquement, comme le reste de l'application.

---

## Installation sur un NAS Synology

L'image est compilée automatiquement par GitHub à chaque modification du code,
puis publiée sur `ghcr.io`. Le NAS se contente de la récupérer : il ne compile
rien, ce qui lui épargne un travail dont il est bien incapable.

### 1. Créer le projet dans Container Manager

**Container Manager** → **Projet** → **Créer** → *Créer un fichier
docker-compose.yml*, puis coller le contenu de
[`docker-compose.synology.yml`](docker-compose.synology.yml).

L'application est ensuite accessible sur `http://adresse-du-nas:8100`.

> Le port 8100 est celui du NAS ; le conteneur, lui, écoute toujours en 8000.
> En cas de conflit, seul le nombre de **gauche** est à changer dans la ligne
> `- "8100:8000"`.

Au premier démarrage, l'application constitue seule son historique : environ
210 Mo d'archives à télécharger et à analyser, soit **cinq à dix minutes**. La
page reste accessible pendant ce temps, simplement dépeuplée. Ensuite, elle se
met à jour toute seule chaque jour à 11 h.

### 2. Rafraîchir à la demande

L'en-tête indique en permanence de quand datent les prix affichés et à quelle
heure aura lieu la prochaine collecte. Le bouton **Mettre à jour** la déclenche
sans attendre — utile avant de prendre la route, ou après une mise à jour de
l'image.

Le démarrage vérifie par ailleurs que rien ne manque en base : référentiel des
stations, enseignes, moyennes nationales, cotations de marché, modèles de
prévision, fraîcheur des relevés. Tout manque déclenche une reconstruction
immédiate, sans attendre le lendemain.

Ce contrôle a été écrit après deux occurrences du même défaut. À chaque mise à
jour apportant un nouveau besoin de données — les modèles d'abord, les
enseignes ensuite — l'application démarrait sans rien reconstruire et affichait
des colonnes vides pendant vingt-quatre heures. Les vérifications sont
désormais réunies dans `carburants/diagnostic.py`, où toute nouveauté ajoute la
sienne.

### 3. Mises à jour automatiques

Le conteneur porte l'étiquette
`com.centurylinklabs.watchtower.scope=gestion-locative`, qui le place sous la
surveillance du Watchtower déjà en service sur le NAS. Aucun second Watchtower
n'est à lancer — et il ne le faudrait pas, le nom de conteneur entrerait en
conflit.

Le cycle complet, sans intervention : modification du code → push sur `main` →
GitHub compile et publie → Watchtower le remarque dans les cinq minutes →
le conteneur redémarre sur la nouvelle version. Les données, logées dans un
volume nommé, traversent l'opération intactes.

Une modification portant uniquement sur la documentation ne déclenche aucune
compilation : recompiler et redéployer une application dont le code n'a pas
bougé ne ferait que la redémarrer pour rien.

### Comparer des stations précises

Une case à cocher **en tête de chaque ligne** de la liste affiche la courbe de
la station sur le graphique, jusqu'à six à la fois — au-delà, les couleurs ne
se distinguent plus. C'est la colonne qu'on parcourt du doigt pour cocher :
elle n'a rien à faire au bout d'un tableau qui défile.

L'historique complet n'est conservé que pour le voisinage de la commune
configurée (soixante kilomètres par défaut) et pour les stations suivies. Tout
garder représenterait onze millions de lignes et quatre cents mégaoctets par
an, au bénéfice d'un usage qui n'existe pas : personne ne consulte la courbe
d'une station qu'il ne fréquentera jamais.

Les autres stations gardent **quatre-vingt-dix jours**, de quoi afficher leurs
variations récentes. Au-delà, la tâche quotidienne élague. Rien n'est perdu
pour autant : le jour où l'on déménage ou l'on suit une nouvelle station, le
programme repère qu'elle est dépourvue d'historique et va le rechercher dans
les archives annuelles. L'élagage est suspendu tant que la commune de référence
reste introuvable, faute de quoi il effacerait précisément ce qu'il doit
protéger.

### En cas d'erreur « unauthorized » au téléchargement

L'image est publiée publiquement et se télécharge sans identification. Si le
NAS venait malgré tout à se plaindre, c'est que la visibilité du paquet a été
modifiée : `github.com/Mathiaspayet?tab=packages` → **suivi-prix-essence** →
*Package settings* → *Change visibility* → **Public**.

### Alertes par courriel (facultatif)

Tout se règle depuis le bouton **Réglages** de la page : serveur de messagerie,
destinataire, choix des alertes actives et de leur sensibilité. Un bouton
*Envoyer un message d'essai* vérifie la configuration et rapporte l'erreur en
clair — une messagerie mal réglée échoue presque toujours en silence.

Avec Gmail, il faut créer un **mot de passe d'application** dans les réglages
de sécurité du compte Google : le mot de passe habituel est systématiquement
refusé par les programmes.

Les lignes `SMTP_*` du fichier compose restent acceptées comme configuration
initiale. Ce qui est saisi dans la page l'emporte sur elles, et effacer un
champ dans la page rend la main au fichier.

> **Cette page règle des identifiants de messagerie et n'est protégée par
> aucun mot de passe par défaut.** C'est acceptable sur un réseau domestique
> fermé. Dès que l'application est publiée au-delà — reverse proxy,
> QuickConnect, ouverture de port — définissez `MOT_DE_PASSE_ADMIN` dans le
> fichier compose. Seule la configuration est alors verrouillée ; la
> consultation reste libre.
>
> Le mot de passe de messagerie est conservé en clair dans la base SQLite, sur
> votre NAS. C'est inévitable : s'authentifier auprès d'un serveur SMTP exige
> de le détenir en clair au moment de l'envoi. Il n'est en revanche jamais
> renvoyé par l'interface, qui peut l'écrire sans jamais le relire.

Cinq événements déclenchent un message, et uniquement au moment où la situation
bascule — jamais tant qu'elle se maintient :

1. la prévision passe à la baisse (inutile de faire le plein tout de suite) ;
2. la prévision passe à la hausse (mieux vaut ne pas attendre) ;
3. le prix chute brutalement — plus de quatre fois le mouvement habituel sur
   trois jours, une occasion qui se referme souvent vite ;
4. une prévision est démentie par les faits, d'au moins trois centimes ;
5. une station suivie descend sous le seuil qu'on lui a fixé.

Les seuils sont calibrés sur l'historique pour produire **une trentaine de
courriels par an**, soit un tous les douze jours. Tout ce qui se déclenche le
même jour part dans un seul message à plusieurs rubriques : trois courriels
d'affilée, ce sont trois courriels ignorés.

---

## Installation sans Docker

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python scripts/initialiser.py      # une seule fois : constitue l'historique
python scripts/entrainer.py        # entraîne les modèles

# Par la suite :
python scripts/entrainer.py --reajuster   # rapide, quotidien
python scripts/entrainer.py --valider     # complet, une fois par mois
uvicorn carburants.web.app:application --host 0.0.0.0 --port 8100
```

### Tests automatiques

```bash
python -m unittest discover -s tests -t .
```

Ils travaillent dans une base temporaire, jamais dans la vraie (voir
`tests/__init__.py`), et n'appellent aucun service extérieur. Les calculs
d'argent de la page trajet y sont vérifiés deux fois : sur des cas calculés à
la main, et contre une recherche exhaustive sur des trajets tirés au hasard.
GitHub les exécute avant chaque publication de l'image : s'ils échouent, rien
n'est déployé.

---

## D'où viennent les données

| Donnée | Source | Fréquence |
|--------|--------|-----------|
| Prix de ~9 800 stations | [data.economie.gouv.fr](https://data.economie.gouv.fr/explore/dataset/prix-des-carburants-en-france-flux-instantane-v2/) | continue |
| Historique depuis 2019 | [donnees.roulez-eco.fr](https://donnees.roulez-eco.fr/) | quotidienne |
| Enseignes des stations | [Référentiel enrichi par OpenStreetMap](https://www.data.gouv.fr/datasets/referentiel-des-noms-et-enseignes-de-stations-service-enrichi-par-openstreetmap) (ODbL) | quotidienne |
| Baril de Brent, gazole et essence de gros | [FRED](https://fred.stlouisfed.org/series/DCOILBRENTEU) (Réserve fédérale de Saint-Louis), ou en secours [l'EIA](https://www.eia.gov/dnav/pet/pet_pri_spt_s1_d.htm) dont elle reprend les chiffres | chaque mercredi, jusqu'au mardi |
| Taux euro/dollar | [Banque centrale européenne](https://data.ecb.europa.eu/data/datasets/EXR), ou en secours la FRED | jours ouvrés, vers 16 h |
| Itinéraires, communes et adresses | [Géoplateforme de l'IGN](https://geoservices.ign.fr/documentation/services/services-geoplateforme/itineraire) | à la demande |
| Fond de carte | [OpenStreetMap](https://www.openstreetmap.org/copyright) | à la demande |

Toutes sont gratuites et ne demandent aucune inscription.

> **Outre-mer :** les départements 971, 972, 973, 974 et 976 ne figurent pas
> dans ces données. Le prix y est fixé chaque mois par arrêté préfectoral et
> s'impose à toutes les stations, qui n'ont donc aucun prix à déclarer. La
> comparaison entre stations n'y aurait de toute façon pas d'objet.

---

## Comment le projet est organisé

```
carburants/
├── config.py              tous les réglages, regroupés ici
├── base.py                schéma de la base SQLite
├── variations.py          ce que le baril et la pompe viennent de faire
├── diagnostic.py          ce qui manque dans la base, et comment le dire
├── reglages.py            réglages modifiables depuis la page
├── alertes.py             courriels
├── sources/
│   ├── stations.py        prix station par station (flux instantané)
│   ├── historique.py      reconstitution de l'historique depuis les archives
│   └── marche.py          Brent et taux de change
├── modele/
│   ├── caracteristiques.py   ce qu'on donne à voir au modèle
│   ├── entrainement.py       entraînement, évaluation, prévision
│   └── palmares.py           les prévisions passées, rejouées honnêtement
├── trajet/
│   ├── itineraire.py      itinéraire et recherche d'adresses (IGN)
│   ├── couloir.py         stations le long du tracé, et de quel côté
│   ├── optimisation.py    où s'arrêter et combien mettre (le calcul exact)
│   └── plan.py            assemble le tout pour la page trajet
└── web/
    ├── app.py             l'application web (FastAPI)
    ├── statiques/         styles et bibliothèques de la page
    └── templates/         les deux pages
scripts/
├── initialiser.py         constitution de l'historique, à lancer une fois
├── mettre_a_jour.py       tâche quotidienne
├── entrainer.py           réentraînement à la demande
└── reconstituer_palmares.py   palmarès des mois passés
tests/                     tests automatiques
```

Pour comprendre le projet, deux fichiers suffisent : `config.py` pour les
réglages, et `modele/caracteristiques.py` pour la manière dont la prévision
est construite. Chacun est abondamment commenté.

---

## Une subtilité qui compte

Le fichier officiel ne contient pas un relevé quotidien par station : une
station n'y publie une ligne que lorsqu'elle **change** son prix. Calculer
naïvement la moyenne des lignes d'un jour donné reviendrait à ne moyenner que
les stations ayant bougé ce jour-là — un échantillon tout sauf représentatif.

`sources/historique.py` reconstitue donc, pour chaque station, le prix en
vigueur chaque jour en propageant le dernier changement connu. C'est ce qui rend
les moyennes comparables d'un jour à l'autre.

---

## Licence

MIT.
