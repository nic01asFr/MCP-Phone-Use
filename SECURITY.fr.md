# Sécurité

*[Read this in English](SECURITY.md)*

Ce document décrit honnêtement le modèle de sécurité de MCP Phone Use — ce qui est testé et confirmé, et ce qui reste une limite acceptée en connaissance de cause. Le code est public : la sécurité de ce projet repose sur la robustesse du modèle et le secret des clés, jamais sur le secret de la conception elle-même.

## Modèle de sécurité

**Double verrou** — aucun outil de contrôle (`get_ui_tree`, `device_action`, `get_screen`) ne répond sans les deux conditions réunies simultanément :
1. Une session OAuth 2.1/PKCE valide côté client MCP
2. L'app Android activement connectée côté téléphone (challenge-response récent, non expiré)

**Après l'enrôlement, aucun secret partagé n'est jamais retransmis.** Le serveur ne connaît que la clé *publique* de l'appareil ; chaque connexion prouve la possession de la clé privée (stockée dans l'Android Keystore, non exportable) en signant un nonce à usage unique.

**Chaque échange du téléphone est authentifié.** Lire les commandes et rendre un résultat exigent la session ouverte par la clé du téléphone. Elle dure 30 minutes au plus et seul un appui sur « Connecter », sur le téléphone, en ouvre une autre. Le bouton « Couper » de la notification l'arrête aussitôt.

**Une commande ne part jamais en retard** : elle disparaît avec l'attente de l'outil qui l'a émise, ou à la fin de la session.

**Des écrans protégés sur le téléphone** : ni lecture, ni image, ni geste quand une banque, une messagerie, un gestionnaire de mots de passe, les réglages, le volet des notifications ou l'app elle-même est visible. Le blocage est fait par l'app Android, donc il tient même si le relais est compromis. Les champs de mot de passe sont masqués et ne peuvent pas être remplis à distance.

**Connexion explicite** : la page nomme le client et le service qui recevra l'accès ; seuls les services de `DEVICE_AGENT_REDIRECT_HOSTS` sont admis. Un jeton de renouvellement rejoué coupe tous les accès issus de la même connexion.

**Un journal sans contenu** : l'action, le client et l'issue, jamais le texte saisi ni l'écran.

**Comparaisons sensibles à temps constant** (mot de passe) — pas de fuite d'information par mesure de temps de réponse.

## Ce qui a été testé activement, pas juste supposé

- Résistance à une attaque de force brute réelle (tentatives rapides et répétées) sur les points d'entrée à secret devinable
- Configuration TLS : version, robustesse du chiffrement, validité et émetteur du certificat, refus des protocoles obsolètes, redirection HTTP → HTTPS
- Comportement face à des entrées volontairement malformées ou surdimensionnées (pas de fuite de trace d'erreur, pas de plantage exploitable)
- Résistance à un remplissage mémoire via les points d'entrée non authentifiés par nature (enregistrement de client OAuth)
- Distinction réelle entre déconnexion légère et révocation d'un appareil (testées séparément, comportements confirmés distincts)

## Limites connues, assumées

- **Conception mono-utilisateur** : un seul compte, pas d'authentification à plusieurs facteurs. Adapté à un usage personnel auto-hébergé, pas à un service partagé entre plusieurs personnes en l'état.
- **Seul l'appairage est gardé sur disque**, si `DEVICE_AGENT_STATE_FILE` est défini : l'identifiant et la clé publique du téléphone. Qui peut écrire ce fichier peut faire accepter un autre téléphone. Sessions, jetons et codes restent en mémoire : un redémarrage les efface. Révocation totale en cas de doute : supprimer ce fichier, puis redémarrer le relais.
- **Un nouvel appareil enrôlé remplace l'ancien** : la clé et la session de l'ancien sont retirées, et le relais l'écrit dans son journal. Aucune notification n'est envoyée.
- **La liste des écrans protégés n'est pas exhaustive** : elle repose sur des noms d'apps. Une banque inconnue, reste visible. Un message en incrustation bloque l'écran pendant qu'il s'affiche, si Android le signale comme fenêtre du système.
- **Un site web ouvert dans le navigateur n'est pas protégé**, même celui d'une banque.
- **Le relais voit ce qui transite** : chiffré en HTTPS sur le réseau, pas de bout en bout. Aucun contenu d'écran ni aucune commande n'est écrit sur disque.
- **Signature de l'app** : les APK distribuées le sont en signature de débogage. Une signature de production reste à la charge de qui déploie sa propre instance (voir `CONTRIBUTING.md`).

## Signaler une vulnérabilité

Projet personnel, sans équipe de sécurité dédiée : ouvrez une issue sur le dépôt, ou contactez directement le mainteneur via son profil GitHub pour tout signalement sensible avant divulgation publique.
