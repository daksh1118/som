{{- define "som.name" -}}som-polypharmacy{{- end -}}

{{- define "som.fullname" -}}
{{- printf "%s-%s" .Release.Name (include "som.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "som.labels" -}}
app.kubernetes.io/name: {{ include "som.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "som.selector" -}}
app.kubernetes.io/name: {{ include "som.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "som.backendImage" -}}
{{- $tag := .tag | default .root.Values.image.tag | default .root.Chart.AppVersion -}}
{{- printf "%s/%s:%s" .root.Values.image.registry .root.Values.image.backend $tag -}}
{{- end -}}

{{- define "som.secretName" -}}{{ include "som.fullname" . }}-secrets{{- end -}}

{{/* Hardened pod/container security settings shared by every workload. */}}
{{- define "som.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: {{ .Values.podSecurity.runAsUser }}
runAsGroup: {{ .Values.podSecurity.runAsGroup }}
fsGroup: {{ .Values.podSecurity.fsGroup }}
seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{- define "som.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
privileged: false
capabilities: { drop: ["ALL"] }
{{- end -}}

{{- define "som.envFrom" -}}
- configMapRef: { name: {{ include "som.fullname" . }}-config }
- secretRef: { name: {{ include "som.secretName" . }} }
{{- end -}}
