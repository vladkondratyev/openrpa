{{- define "gebrpa.name" -}}{{ .Chart.Name }}{{- end -}}
{{- define "gebrpa.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}{{ .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else -}}{{ printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" }}{{- end -}}
{{- end -}}
{{- define "gebrpa.labels" -}}
app.kubernetes.io/name: {{ include "gebrpa.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}
{{- define "gebrpa.selector" -}}
app.kubernetes.io/name: {{ include "gebrpa.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
{{- define "gebrpa.secretName" -}}{{ default (include "gebrpa.fullname" .) .Values.existingSecret }}{{- end -}}
{{- define "gebrpa.tag" -}}{{ default .Chart.AppVersion .Values.image.tag }}{{- end -}}
