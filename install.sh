#!/usr/bin/env bash
# MCP Phone Use — installation du relais sur SSPCloud / Onyxia, depuis un terminal de pod.
# MCP Phone Use — install the relay on SSPCloud / Onyxia from a pod terminal.
#
# Prerequis / Prerequisite : a Jupyter (or VS Code) service launched with
#   kubernetes.role = edit      (the "view" role cannot create anything)
#
#   curl -fsSL https://raw.githubusercontent.com/nic01asFr/MCP-Phone-Use/main/install.sh | bash
#
# Ce que fait le script / What it does:
#   1. verifie les droits (edit) et les outils (helm, kubectl)
#   2. calcule l'adresse du relais : user-<idep>-<release>.<domaine>
#   3. genere le mot de passe (jamais affiche tant que SHOW_NOTES n'est pas actif)
#   4. installe / met a jour le chart Helm mcp-phone-use
#   5. enregistre le service dans Onyxia « Mes services » (secret de metadonnees)
#   6. teste /healthz et affiche les consignes (NOTES.txt : URL du connecteur + identifiants)
#
# Variables (toutes optionnelles) :
#   RELEASE        nom de la release                       (defaut : phone-use)
#   NAMESPACE      namespace cible                         (defaut : celui du pod)
#   OWNER          identifiant utilisateur / login         (defaut : namespace sans "user-")
#   DOMAIN         domaine des services                    (defaut : user.lab.sspcloud.fr)
#   HOST           adresse complete du relais              (defaut : user-<OWNER>-<RELEASE>.<DOMAIN>)
#   LANGUAGE       langue des consignes fr|en              (defaut : fr)
#   CHART_VERSION  version du chart                        (defaut : la derniere)
#   REPO_URL       depot Helm                              (defaut : celui du projet)
#   SHOW_NOTES     false pour ne pas afficher le mot de passe dans le terminal (defaut : true)
#   HELM_TIMEOUT   attente du demarrage du pod                (defaut : 15m ; le cluster peut etre sature)
#   DRY_RUN        true pour afficher les commandes sans rien creer
set -euo pipefail

RELEASE="${RELEASE:-phone-use}"
REPO_URL="${REPO_URL:-https://raw.githubusercontent.com/nic01asFr/MCP-Phone-Use/main/helm-repo}"
REPO_NAME="phone-use-cat"
CHART="mcp-phone-use"
DOMAIN="${DOMAIN:-user.lab.sspcloud.fr}"
LANGUAGE="${LANGUAGE:-fr}"
SHOW_NOTES="${SHOW_NOTES:-true}"
DRY_RUN="${DRY_RUN:-false}"
HELM_TIMEOUT="${HELM_TIMEOUT:-15m}"

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\033[31mErreur / Error: %s\033[0m\n' "$*" >&2; exit 1; }
run() { if [ "$DRY_RUN" = "true" ]; then printf '[dry-run] %s\n' "$*" | sed -E 's/(auth\.password=)[^ ]+/\1***/'; else "$@"; fi; }

for bin in helm kubectl; do
  command -v "$bin" >/dev/null 2>&1 || die "$bin introuvable / not found"
done

# --- 1. namespace + droits ---------------------------------------------------
NS="${NAMESPACE:-}"
if [ -z "$NS" ]; then
  NS="$(cat /var/run/secrets/kubernetes.io/serviceaccount/namespace 2>/dev/null || true)"
fi
[ -n "$NS" ] || die "namespace inconnu : lancez ce script depuis un pod SSPCloud ou definissez NAMESPACE"

if [ "$DRY_RUN" != "true" ]; then
  if [ "$(kubectl auth can-i create deployments -n "$NS" 2>/dev/null || true)" != "yes" ]; then
    die "ce pod n'a pas le droit de creer un Deployment dans '$NS'.
  Relancez un service Jupyter avec  kubernetes.role = edit  (onglet Kubernetes du formulaire Onyxia),
  puis relancez ce script.
  This pod cannot create Deployments in '$NS': relaunch the service with kubernetes.role = edit."
  fi
fi

# --- 2. adresse du relais ------------------------------------------------------
OWNER="${OWNER:-${NS#user-}}"
HOST="${HOST:-user-${OWNER}-${RELEASE}.${DOMAIN}}"
say "Release « $RELEASE » dans $NS — adresse : https://$HOST"

# --- 3. mot de passe -------------------------------------------------------------
# Premiere installation : on genere un mot de passe. Mise a jour : on ne passe rien,
# le chart conserve le secret existant (policy keep + lookup) — le mot de passe ne change pas.
PW_ARGS=()
if helm status "$RELEASE" -n "$NS" >/dev/null 2>&1; then
  say "Release existante : mise a jour, le mot de passe actuel est conserve"
else
  PASSWORD="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 40 || true)"
  [ "${#PASSWORD}" -ge 32 ] || die "generation du mot de passe impossible"
  PW_ARGS=(--set-string "auth.password=$PASSWORD")
  unset PASSWORD
fi

# --- 4. chart Helm -----------------------------------------------------------------
say "Depot Helm du projet"
run helm repo add "$REPO_NAME" "$REPO_URL" --force-update >/dev/null
run helm repo update "$REPO_NAME" >/dev/null

VERSION_ARGS=()
[ -n "${CHART_VERSION:-}" ] && VERSION_ARGS=(--version "$CHART_VERSION")

say "Installation du chart $CHART"
run helm upgrade --install "$RELEASE" "$REPO_NAME/$CHART" \
  --namespace "$NS" \
  --set "fullnameOverride=$RELEASE" \
  --set "app.host=$HOST" \
  --set "auth.username=$OWNER" \
  --set "userPreferences.language=$LANGUAGE" \
  ${PW_ARGS[@]+"${PW_ARGS[@]}"} \
  ${VERSION_ARGS[@]+"${VERSION_ARGS[@]}"} \
  --wait --timeout "$HELM_TIMEOUT"

# --- 5. « Mes services » ---------------------------------------------------------------
say "Enregistrement dans Onyxia « Mes services »"
if [ "$DRY_RUN" = "true" ]; then
  echo "[dry-run] kubectl create secret generic sh.onyxia.release.v1.$RELEASE --type=onyxia.sh/release.v1 ..."
else
  kubectl create secret generic "sh.onyxia.release.v1.${RELEASE}" -n "$NS" \
    --type=onyxia.sh/release.v1 \
    --from-literal=owner="$OWNER" \
    --from-literal=friendlyName="MCP Phone Use" \
    --from-literal=catalog="$CHART" \
    --from-literal=share=false \
    --dry-run=client -o yaml | kubectl apply -f - >/dev/null 2>&1 \
    || echo "Avertissement : service non reference dans « Mes services » (secret de metadonnees non cree)." >&2
fi

# --- 6. verification + consignes ----------------------------------------------------------
if [ "$DRY_RUN" != "true" ]; then
  say "Test de https://$HOST/healthz"
  ok=false
  for _ in $(seq 1 12); do
    if [ "$(curl -s -o /dev/null -m 10 -w '%{http_code}' "https://$HOST/healthz" 2>/dev/null || true)" = "200" ]; then ok=true; break; fi
    sleep 5
  done
  if [ "$ok" = "true" ]; then echo "OK : le relais repond."; else
    echo "Le relais ne repond pas encore (l'ingress peut mettre une minute) : relancez  curl https://$HOST/healthz" >&2
  fi

  if [ "$SHOW_NOTES" = "true" ]; then
    say "Consignes (conservees dans Onyxia : Mes services -> $RELEASE -> Ouvrir)"
    helm get notes "$RELEASE" -n "$NS"
  else
    say "Consignes : Onyxia -> Mes services -> $RELEASE -> Ouvrir   (ou : helm get notes $RELEASE -n $NS)"
  fi
fi
