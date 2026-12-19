{{/*
Expand the name of the chart.
*/}}
{{- define "securepipeline.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "securepipeline.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Common labels applied to every workload.
*/}}
{{- define "securepipeline.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/name: {{ include "securepipeline.name" . }}
{{- end }}

{{/*
Return the namespace for this Helm release.
*/}}
{{- define "securepipeline.namespace" -}}
{{- .Release.Namespace -}}
{{- end }}

{{/*
Selector labels (matchLabels) for a given component. Usage:
   {{ include "securepipeline.selectorLabels" (dict "ctx" . "component" "gateway") }}
*/}}
{{- define "securepipeline.selectorLabels" -}}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
Render the fully-qualified image reference for a component. Usage:
   {{ include "securepipeline.image" (dict "ctx" . "component" .Values.gateway) }}
*/}}
{{- define "securepipeline.image" -}}
{{- printf "%s/%s/%s:%s" .ctx.Values.global.imageRegistry .ctx.Values.global.imageOwner .component.image.repository (default .ctx.Chart.AppVersion .component.image.tag) -}}
{{- end }}

{{/*
Render an infrastructure (non-application) image reference, honouring an
optional immutable digest pin. Usage:
   {{ include "securepipeline.datastoreImage" (dict "image" .Values.postgres.image) }}
When `digest` is set the rendered reference is `repo:tag@sha256:...`, which is
the recommended production form: the tag stays human-readable while the digest
guarantees the bytes cannot change under us.
*/}}
{{- define "securepipeline.datastoreImage" -}}
{{- if .image.digest -}}
{{- printf "%s:%s@%s" .image.repository .image.tag .image.digest -}}
{{- else -}}
{{- printf "%s:%s" .image.repository .image.tag -}}
{{- end -}}
{{- end }}

{{/*
ServiceAccount name for a component (one dedicated account per workload).
Usage: {{ include "securepipeline.serviceAccountName" (dict "ctx" . "component" "gateway") }}
*/}}
{{- define "securepipeline.serviceAccountName" -}}
{{- printf "%s-%s" (include "securepipeline.fullname" .ctx) .component -}}
{{- end }}

{{/*
Standard imagePullSecrets block.
*/}}
{{- define "securepipeline.imagePullSecrets" -}}
{{- if .Values.global.imagePullSecrets }}
imagePullSecrets:
{{- range .Values.global.imagePullSecrets }}
  - name: {{ . }}
{{- end }}
{{- end }}
{{- end }}