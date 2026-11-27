{{/* Helpers du chart mcp-phone-use */}}

{{- define "mcp-phone-use.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "mcp-phone-use.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "mcp-phone-use.labels" -}}
helm.sh/chart: {{ include "mcp-phone-use.chart" . }}
{{ include "mcp-phone-use.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: onyxia
{{- end -}}

{{- define "mcp-phone-use.selectorLabels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* Identifiant de connexion : fourni, sinon « admin ». */}}
{{- define "mcp-phone-use.username" -}}
{{- default "admin" .Values.auth.username -}}
{{- end -}}

{{/*
  DEVICE_AGENT_PASSWORD — stable entre upgrades :
    1. Si valeur explicite fournie (auth.password) → on l'utilise.
    2. Sinon, si le Secret existe déjà → on réutilise (jamais régénéré).
    3. Sinon → on génère un mot de passe aléatoire de 48 caractères.
  L'auteur du chart ne connaît jamais ce mot de passe : il naît dans le namespace
  du user et n'en sort pas.
*/}}
{{- define "mcp-phone-use.password" -}}
{{- if .Values.auth.password -}}
{{- .Values.auth.password -}}
{{- else -}}
{{- $existing := (lookup "v1" "Secret" .Release.Namespace (include "mcp-phone-use.fullname" .)) -}}
{{- if and $existing $existing.data (index $existing.data "DEVICE_AGENT_PASSWORD") -}}
{{- index $existing.data "DEVICE_AGENT_PASSWORD" | b64dec -}}
{{- else -}}
{{- randAlphaNum 48 -}}
{{- end -}}
{{- end -}}
{{- end -}}
