# Contrat du plugin QGIS (ALIGN Connector)

Ce que le plugin garantit, une promesse par ligne. Benjamin relit et corrige cette page, pas le code.

**Validé par Benjamin le 28 décembre 2026**, pour la version 0.8.0.

Chaque promesse porte un numéro, et le test qui la prouve porte le même (`@QG-n`, dossier `scripts/`). Les 24 promesses ont un test automatique, et tous ces tests passent. La colonne « Aussi essayé » dit ce qui a été fait depuis un vrai QGIS vers un vrai ALIGN de développement, les 27 et 28 décembre 2026, sous Linux. Ces essais ont trouvé des défauts que les tests ne voyaient pas ; ils sont corrigés, et chacun a maintenant son test.

## Publier

| N° | Promesse | Aussi essayé |
|---|---|---|
| QG-1 | Un projet publié avec « Créer aussi une carte web » donne une carte avec ses couches, dans le même ordre, affichées ou masquées comme dans QGIS, et ouverte au même endroit. | oui |
| QG-2 | Une couche vecteur arrive avec toutes ses entités, leurs attributs et leur position exacte. Formats : GeoPackage, Shapefile, GeoJSON, FlatGeobuf, GML, KML, KMZ, GPX, MapInfo TAB, File Geodatabase, SpatiaLite, CSV avec X et Y, couche temporaire, couche virtuelle. | oui |
| QG-3 | Un raster arrive avec ses valeurs, ses bandes et sa position exacte. Formats : GeoTIFF, JPEG et PNG avec fichier de calage, JPEG 2000, grille ASCII, IMG, VRT, NetCDF, GeoPackage. | oui |
| QG-4 | Un fichier déjà prêt pour le web part tel quel, sans être réécrit : GeoTIFF, FlatGeobuf en WGS 84, MBTiles vecteur. | oui |
| QG-5 | D'un service web (WMS, WMTS, WFS, XYZ), le plugin n'envoie que l'adresse, jamais les données. Il refuse une adresse qui contient une clé. | oui |
| QG-6 | Une couche que le plugin ne peut pas publier reste dans la liste, avec la raison. Elle n'est jamais oubliée en silence. | oui |
| QG-7 | Publier ne modifie jamais vos fichiers ni les données de vos couches. | oui |
| QG-8 | Le plugin envoie ce que la couche contient dans QGIS : le filtre, la sélection demandée et les modifications pas encore enregistrées sont respectés. | oui |

## Le style

| N° | Promesse | Aussi essayé |
|---|---|---|
| QG-9 | La carte web garde les couleurs, les épaisseurs, les contours, l'opacité, les classes de couleurs, les étiquettes simples et les symboles SVG. | oui, comparé à l'œil |
| QG-10 | Ce que la carte web ne sait pas garder (hachures, tirets, règles complexes, police) est annoncé avant l'envoi. | oui |

## L'envoi

| N° | Promesse | Aussi essayé |
|---|---|---|
| QG-11 | Après une coupure de quelques secondes, l'envoi reprend où il s'était arrêté. « Annuler » arrête l'envoi. | oui, avec 27 Mo et une coupure de 4 secondes |
| QG-12 | Publier à nouveau une couche vecteur remplace la même donnée sur ALIGN, donc les cartes qui l'utilisent suivent. Le plugin nomme les champs ajoutés ou supprimés. | oui |
| QG-13 | S'il n'y a plus assez de place ou de crédits, ou si votre rôle ne le permet pas, aucune donnée n'est envoyée. | oui |
| QG-14 | Un refus dit toujours pourquoi, dans la langue de QGIS (français ou anglais). Seul un refus inhabituel d'ALIGN est montré tel qu'ALIGN l'écrit, en anglais. | oui |

## La sécurité

| N° | Promesse | Aussi essayé |
|---|---|---|
| QG-15 | La connexion à ALIGN est gardée chiffrée par QGIS. Elle n'est jamais écrite dans le projet ni dans les réglages : on peut partager son projet. | oui |
| QG-16 | La clé de connexion n'est envoyée qu'à ALIGN, jamais à un autre serveur. | oui |
| QG-17 | Se déconnecter ferme aussi la session chez ALIGN. Si ALIGN ne le confirme pas, le plugin le dit. | oui |
| QG-18 | Le plugin n'envoie aucune statistique. Il ne contacte qu'ALIGN et l'espace de stockage qu'ALIGN lui indique. | oui |
| QG-19 | Le diagnostic à coller dans un rapport de bug ne contient ni clé de connexion ni adresse e-mail. | oui |

## Dans QGIS

| N° | Promesse | Aussi essayé |
|---|---|---|
| QG-20 | Le plugin fonctionne de QGIS 3.22 à QGIS 4.2. | oui, sur 3.22, 3.44 et 4.2 |
| QG-21 | Tous les textes du plugin existent en français et en anglais. | oui, écrans relus en français |
| QG-22 | L'outil de la boîte de traitements publie une couche comme le panneau, sans ouvrir de navigateur. | oui |
| QG-23 | Il n'y a rien d'autre à installer que le plugin. | oui |
| QG-24 | Désactiver le plugin retire tous ses boutons et ses menus de QGIS. | oui, sur 3.22 et 3.44 |

## Ce qu'aucun test automatique ne vérifie

- **Le vrai ALIGN.** Les tests parlent à une imitation d'ALIGN. Le parcours complet a été essayé sur un ALIGN de développement, jamais sur aligngeo.com avec la 0.8.0.
- **Chaque version de QGIS.** Les tests du contrat ont été lancés sur QGIS 3.22, 3.44 et 4.2. Les versions entre les deux ne l'ont pas été.
- **La traduction, à l'écran.** Le test lit le code et compare les listes de textes. Une phrase très courte pourrait lui échapper.
- **Un poste de travail Windows, et macOS.** Sous Windows, avec QGIS 3.44, un test ouvre QGIS avec sa fenêtre, installe l'extension, se connecte par le navigateur, publie, ferme et rouvre QGIS. Il tourne sur une machine neuve de GitHub, pas sur un poste protégé par une entreprise. macOS n'a pas été essayé.
- **L'apparence de la carte.** Les images de QGIS et de la carte web ont été comparées à l'œil.
- **PostGIS et GeoParquet.** Essayés manuellement, avec succès.
- **Une longue coupure.** Après environ 15 secondes sans réseau, l'envoi s'arrête et le plugin le dit. Publier à nouveau repart du début.

## Prévu dans le code, jamais essayé

Le plugin ne promet rien sur ces sources : DXF, OSM PBF, GeoRSS, HDF, Zarr, OGC API Features, ArcGIS, tuiles vectorielles, COG et PMTiles à distance, nuages de points et 3D Tiles par adresse.

## Pas encore au contrat

**Les services d'entités modifiables** (éditer une couche d'ALIGN depuis QGIS). Le code et ses tests existent, mais ALIGN ne propose pas encore cette fonction. Leurs promesses seront écrites et validées avant sa mise en service.

## Changer le contrat

1. On écrit la promesse, en une phrase.
2. Benjamin la valide.
3. On écrit son test, puis le code.
4. Si le test échoue, on corrige le code, jamais la promesse ni le test.

Si la promesse elle-même est fausse, on s'arrête et on demande à Benjamin. Un numéro abandonné n'est pas réutilisé. `python scripts/contract_check.py` échoue si une promesse n'a pas de test, ou un test pas de promesse. La CI lance ces tests à chaque changement, sur QGIS 3.22, 3.44 et 4.2 sous Linux, et sur QGIS 3.44 sous Windows.
